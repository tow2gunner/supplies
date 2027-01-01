import base64
import hashlib
import hmac
import os
import re
import secrets
import sys
import time
from urllib.parse import quote

import segno
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import abort, current_app, g, jsonify, make_response, request, send_file
from werkzeug.security import generate_password_hash, check_password_hash

COOKIE = '__Host-supplies'
IDLE = '12 hours'        # signed out after this long without activity
LIFETIME = '7 days'      # signed out after this long in any case
CODE_WAIT = '5 minutes'  # time to enter a code after the password
LOCK_WINDOW = '15 minutes'
# Verified when a username does not exist, so the response takes as long.
DUMMY_HASH = generate_password_hash(secrets.token_hex(16))

# Endpoints available before sign-in is complete, by stage.
PUBLIC = {'health', 'home', 'security', 'session', 'login'}
STAGES = {
    'code': PUBLIC | {'login_code', 'logout'},
    'setup': PUBLIC | {'totp_setup', 'totp_enable', 'logout'},
}


def login_name(value):
    return isinstance(value, str) and re.fullmatch('[a-zA-Z0-9_.-]{1,64}', value)


def valid_password(value):
    return isinstance(value, str) and 12 <= len(value) <= 128


def initialize(db):
    with db() as con:
        con.execute('LOCK TABLE accounts IN EXCLUSIVE MODE')
        if con.execute('SELECT 1 FROM accounts LIMIT 1').fetchone():
            return
        name, password = [s.split(':',1)[1].strip() for s in sys.stdin.read().strip().splitlines()[:2]]
        if not login_name(name) or not valid_password(password):
            raise SystemExit('Invalid bootstrap credentials')
        con.execute('INSERT INTO accounts(username,hash,admin) VALUES (%s,%s,true)', (name,generate_password_hash(password)))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def totp_cipher():
    """The key is in .env, never in the database, so a dump does not reveal TOTP secrets."""
    value = os.environ.get('TOTP_KEY', '')
    return AESGCM(bytes.fromhex(value)) if re.fullmatch('[0-9a-f]{64}', value) else None


def seal(secret, username):
    nonce = secrets.token_bytes(12)
    return base64.b64encode(nonce+totp_cipher().encrypt(nonce, secret.encode(), username.encode())).decode()


def unseal(sealed, username):
    """Return the secret, or None if TOTP_KEY is missing or not the one used to encrypt it."""
    cipher, raw = totp_cipher(), base64.b64decode(sealed)
    try:
        return cipher and cipher.decrypt(raw[:12], raw[12:], username.encode()).decode()
    except InvalidTag:
        return None


def totp_code(key, step):
    """RFC 6238: SHA-1, 30 second steps, six digits."""
    mac = hmac.new(base64.b32decode(key), step.to_bytes(8, 'big'), hashlib.sha1).digest()
    at = mac[-1] & 15
    return str((int.from_bytes(mac[at:at+4], 'big') & 0x7fffffff) % 1000000).zfill(6)


def totp_step(key, code):
    """Return the time step that code belongs to, allowing 30 seconds of clock drift."""
    now = int(time.time()) // 30
    for step in (now, now-1, now+1):
        if hmac.compare_digest(totp_code(key, step), code):
            return step


def clean_code(value):
    return re.sub(r'[\s-]', '', value).upper() if isinstance(value, str) and len(value) <= 64 else ''


def client_ip():
    return request.headers.get('X-Real-IP', request.remote_addr)


def register(app, db):
    with db() as con:
        con.execute('''CREATE TABLE IF NOT EXISTS accounts (username text PRIMARY KEY, hash text NOT NULL, admin boolean NOT NULL);
        ALTER TABLE accounts ADD COLUMN IF NOT EXISTS totp text,
            ADD COLUMN IF NOT EXISTS totp_pending text,
            ADD COLUMN IF NOT EXISTS totp_step bigint NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS recovery text[] NOT NULL DEFAULT '{}';
        CREATE TABLE IF NOT EXISTS sessions (token text PRIMARY KEY, username text NOT NULL REFERENCES accounts ON DELETE CASCADE,
            waiting boolean NOT NULL, created timestamptz NOT NULL DEFAULT now(), seen timestamptz NOT NULL DEFAULT now());
        CREATE TABLE IF NOT EXISTS failures (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, username text NOT NULL,
            ip text NOT NULL, kind text NOT NULL, at timestamptz NOT NULL DEFAULT now());
        CREATE TABLE IF NOT EXISTS settings (only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row), require_totp boolean NOT NULL DEFAULT false);
        INSERT INTO settings DEFAULT VALUES ON CONFLICT DO NOTHING''')

    def body():
        data = request.get_json()
        if not isinstance(data, dict):
            abort(400, 'Invalid request.')
        return data

    def attempt(username, kind):
        """Record a failure before checking a secret, so parallel guesses all count.

        The caller removes it with passed() when the secret was right.
        """
        ip = client_ip()
        with db() as con:
            con.execute('DELETE FROM failures WHERE at < now()-%s::interval', (LOCK_WINDOW,))
            row = con.execute('INSERT INTO failures(username,ip,kind) VALUES (%s,%s,%s) RETURNING id', (username,ip,kind)).fetchone()[0]
        with db() as con:
            pair, user, address = con.execute('''SELECT count(*) FILTER (WHERE username=%s AND ip=%s),
                count(*) FILTER (WHERE username=%s), count(*) FILTER (WHERE ip=%s) FROM failures WHERE kind=%s''',
                (username,ip,username,ip,kind)).fetchone()
            # A code is only asked for after the right password, so its limit ignores the address.
            blocked = user > 5 if kind == 'code' else pair > 5 or user > 50 or address > 50
            if blocked:
                con.execute('DELETE FROM failures WHERE id=%s', (row,))
        if blocked:
            current_app.logger.warning('Sign-in blocked: too many attempts (%s) for %s from %s', kind, username, ip)
            abort(429, 'Too many attempts. Try again in 15 minutes.')
        return row

    def passed(row):
        with db() as con:
            con.execute('DELETE FROM failures WHERE id=%s', (row,))

    def check_password(username, password):
        row = attempt(username, 'password')
        with db() as con:
            found = con.execute('SELECT hash FROM accounts WHERE username=%s', (username,)).fetchone()
        usable = isinstance(password, str) and len(password) <= 128
        if not check_password_hash(found[0] if found else DUMMY_HASH, password if usable else '') or not found:
            current_app.logger.warning('Wrong password for %s from %s', username, client_ip())
            return False
        passed(row)
        return True

    def check_code(username, value):
        """Accept a current authenticator code or an unused recovery code, once."""
        code = clean_code(value)
        row = attempt(username, 'code')
        with db() as con:
            sealed = con.execute('SELECT totp FROM accounts WHERE username=%s', (username,)).fetchone()
            ok = False
            if sealed and sealed[0]:
                if re.fullmatch('[0-9]{6}', code):
                    key = unseal(sealed[0], username)
                    if not key:
                        current_app.logger.error('Cannot decrypt the authenticator secret for %s. Check TOTP_KEY in .env.', username)
                    step = totp_step(key, code) if key else None
                    ok = step and con.execute('UPDATE accounts SET totp_step=%s WHERE username=%s AND totp=%s AND totp_step<%s',
                        (step,username,sealed[0],step)).rowcount == 1
                elif code:
                    used = digest(code)
                    ok = con.execute('UPDATE accounts SET recovery=array_remove(recovery,%s) WHERE username=%s AND %s=ANY(recovery)',
                        (used,username,used)).rowcount == 1
        if not ok:
            current_app.logger.warning('Wrong code for %s from %s', username, client_ip())
            return False
        passed(row)
        return True

    def start_session(username, waiting):
        """Replace the current session, so a token from before sign-in is never upgraded."""
        token = secrets.token_urlsafe(32)
        with db() as con:
            con.execute('DELETE FROM sessions WHERE token=%s OR created < now()-%s::interval OR seen < now()-%s::interval',
                (digest(request.cookies.get(COOKIE,'')),LIFETIME,IDLE))
            con.execute('INSERT INTO sessions(token,username,waiting) VALUES (%s,%s,%s)', (digest(token),username,waiting))
            if not waiting:
                con.execute("DELETE FROM failures WHERE username=%s AND (kind='code' OR ip=%s)", (username,client_ip()))
        response = make_response({'stage': 'code' if waiting else 'ready'})
        response.set_cookie(COOKIE, token, max_age=7*86400, secure=True, httponly=True, samesite='Lax', path='/')
        return response

    def end_sessions(con, username, keep_current=False):
        con.execute('DELETE FROM sessions WHERE username=%s AND token<>%s', (username,g.token if keep_current else ''))

    def new_recovery(con, username):
        codes = [base64.b32encode(secrets.token_bytes(10)).decode() for _ in range(10)]
        con.execute('UPDATE accounts SET recovery=%s WHERE username=%s', ([digest(c) for c in codes],username))
        return ['-'.join(c[i:i+4] for i in range(0,16,4)) for c in codes]

    @app.before_request
    def authenticate():
        g.stage, g.username, g.admin, g.totp, g.require, g.token = 'login', None, False, False, False, ''
        if request.endpoint == 'health':
            return
        # Browsers cannot send this header or JSON from another site's form.
        if request.method == 'POST' and (request.headers.get('X-Supplies') != '1' or not request.is_json):
            abort(400, 'Invalid request.')
        token = request.cookies.get(COOKIE)
        if token:
            token = digest(token)
            with db() as con:
                row = con.execute('''SELECT s.username, a.admin, a.totp IS NOT NULL, s.waiting, (SELECT require_totp FROM settings),
                    s.seen < now()-interval '1 minute'
                    FROM sessions s JOIN accounts a USING (username) WHERE s.token=%s AND s.created > now()-%s::interval
                    AND s.seen > now()-%s::interval''', (token,LIFETIME,IDLE)).fetchone()
                if row and row[3] and not con.execute('SELECT 1 FROM sessions WHERE token=%s AND created > now()-%s::interval', (token,CODE_WAIT)).fetchone():
                    row = None
                if row:
                    g.token = token
                    g.username, g.admin, g.totp, waiting, g.require, stale = row
                    g.stage = 'code' if waiting else 'setup' if g.require and not g.totp else 'ready'
                    if stale and not waiting:
                        con.execute('UPDATE sessions SET seen=now() WHERE token=%s', (token,))
        if g.stage != 'ready' and request.endpoint not in STAGES.get(g.stage, PUBLIC):
            abort(401, 'Sign in required.')

    @app.get('/health')
    def health():
        return 'ok'

    @app.get('/security')
    def security():
        return send_file('signin.html')

    @app.get('/session')
    def session():
        if g.stage in ('login', 'code'):
            return {'stage': g.stage}
        with db() as con:
            left = con.execute('SELECT cardinality(recovery) FROM accounts WHERE username=%s', (g.username,)).fetchone()[0]
        return {'stage': g.stage, 'username': g.username, 'totp': g.totp, 'required': g.require, 'recoveryLeft': left}

    @app.post('/login')
    def login():
        data = body()
        username = data.get('username')
        if not login_name(username) or not check_password(username, data.get('password')):
            abort(400, 'Wrong username or password.')
        with db() as con:
            row = con.execute('SELECT totp IS NOT NULL FROM accounts WHERE username=%s', (username,)).fetchone()
        if not row:
            abort(400, 'Wrong username or password.')
        return start_session(username, row[0])

    @app.post('/login/code')
    def login_code():
        if g.stage != 'code':
            abort(400, 'Sign in again.')
        if not check_code(g.username, body().get('code')):
            abort(400, 'Wrong or already used code.')
        return start_session(g.username, False)

    @app.post('/logout')
    def logout():
        with db() as con:
            con.execute('DELETE FROM sessions WHERE token=%s', (g.token,))
        response = make_response({'stage': 'login'})
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite='Lax', path='/')
        return response

    @app.post('/totp/setup')
    def totp_setup():
        if g.totp:
            abort(400, 'Two-step sign-in is already on.')
        if not totp_cipher():
            abort(400, 'TOTP_KEY is missing. Ask an administrator to run install.sh again.')
        if not check_password(g.username, body().get('password')):
            abort(400, 'Wrong password.')
        key = base64.b32encode(secrets.token_bytes(20)).decode()
        with db() as con:
            con.execute('UPDATE accounts SET totp_pending=%s WHERE username=%s', (seal(key,g.username),g.username))
        label = quote('Supplies:'+g.username+'@'+request.host.rsplit(':',1)[0], safe=':@')
        uri = 'otpauth://totp/'+label+'?secret='+key+'&issuer=Supplies&algorithm=SHA1&digits=6&period=30'
        return {'key': key, 'uri': uri, 'qr': segno.make(uri, error='m', micro=False).svg_data_uri(scale=5, border=4, dark='#000', light='#fff')}

    @app.post('/totp/enable')
    def totp_enable():
        code = clean_code(body().get('code'))
        with db() as con:
            sealed = con.execute('SELECT totp_pending FROM accounts WHERE username=%s', (g.username,)).fetchone()[0]
            key = unseal(sealed, g.username) if sealed else None
            if g.totp or not key:
                abort(400, 'Start the setup again.')
            step = totp_step(key, code)
            if not step:
                abort(400, 'Wrong code. Check that the clock on your device and on the server is right.')
            if not con.execute('UPDATE accounts SET totp=totp_pending, totp_pending=NULL, totp_step=%s WHERE username=%s AND totp_pending=%s',
                    (step,g.username,sealed)).rowcount:
                abort(400, 'Start the setup again.')
            codes = new_recovery(con, g.username)
            end_sessions(con, g.username, keep_current=True)
        return {'recovery': codes}

    def confirm_both():
        data = body()
        if not g.totp:
            abort(400, 'Two-step sign-in is off.')
        if not check_password(g.username, data.get('password')):
            abort(400, 'Wrong password.')
        if not check_code(g.username, data.get('code')):
            abort(400, 'Wrong or already used code.')

    @app.post('/totp/recovery')
    def totp_recovery():
        confirm_both()
        with db() as con:
            return {'recovery': new_recovery(con, g.username)}

    @app.post('/totp/disable')
    def totp_disable():
        if g.require:
            abort(400, 'An administrator requires two-step sign-in.')
        confirm_both()
        with db() as con:
            clear_totp(con, g.username)
            end_sessions(con, g.username, keep_current=True)
        return {'saved': True}

    @app.route('/accounts', methods=['GET','POST'])
    def accounts():
        if request.method == 'POST':
            return change_account(body())
        with db() as con:
            rows=con.execute('SELECT username,admin,totp IS NOT NULL FROM accounts WHERE %s OR username=%s ORDER BY username',(g.admin,g.username))
            return jsonify(users=[dict(username=n,admin=a,totp=t) for n,a,t in rows],requireTotp=g.require)

    def change_account(data):
        name=data.get('username')
        action=data.get('action')
        if action not in ('add','remove','password','reset_totp','require_totp') or (action!='require_totp' and not login_name(name)):
            abort(400,'Check username or action.')
        own=name==g.username
        if not g.admin and not (own and action=='password'):
            abort(400,'Administrator required.')
        if own and action=='password' and not check_password(g.username,data.get('current')):
            abort(400,'Your current password is wrong.')
        with db() as con:
            con.execute('LOCK TABLE accounts IN EXCLUSIVE MODE')
            current=con.execute('SELECT a.admin FROM accounts a JOIN sessions s USING (username) WHERE s.token=%s',(g.token,)).fetchone()
            if not current or current[0]!=g.admin:
                abort(400,'Sign in again.')
            if action=='require_totp':
                require=data.get('require') is True
                if require and not g.totp:
                    abort(400,'Turn on two-step sign-in for your own account first.')
                con.execute('UPDATE settings SET require_totp=%s',(require,))
                return {'saved':True}
            found=con.execute('SELECT admin FROM accounts WHERE username=%s',(name,)).fetchone()
            if action=='add':
                if found:
                    abort(400,'Username already exists.')
            elif not found:
                abort(400,'Account no longer exists.')
            if action=='remove':
                if own:
                    abort(400,'You cannot remove your own account.')
                con.execute('DELETE FROM accounts WHERE username=%s',(name,))
            elif action=='reset_totp':
                if own:
                    abort(400,'Turn off two-step sign-in for your own account on the Two-step sign-in page.')
                clear_totp(con,name)
                end_sessions(con,name)
            else:
                password=data.get('password')
                if not valid_password(password):
                    abort(400,'Use 12 to 128 characters.')
                hashed=generate_password_hash(password)
                if action=='add':
                    con.execute('INSERT INTO accounts(username,hash,admin) VALUES (%s,%s,%s)',(name,hashed,data.get('admin') is True))
                else:
                    con.execute('UPDATE accounts SET hash=%s WHERE username=%s',(hashed,name))
                    end_sessions(con,name,keep_current=own)
            return {'saved':True}


def clear_totp(con, username):
    con.execute("UPDATE accounts SET totp=NULL,totp_pending=NULL,recovery='{}' WHERE username=%s",(username,))


def command(args):
    """Host-side recovery: python accounts.py unlock|reset-totp USERNAME"""
    if len(args) != 2 or args[0] not in ('unlock','reset-totp'):
        raise SystemExit('Usage: python accounts.py unlock|reset-totp USERNAME')
    from app import db
    with db() as con:
        if not con.execute('SELECT 1 FROM accounts WHERE username=%s',(args[1],)).fetchone():
            raise SystemExit('No such account.')
        con.execute('DELETE FROM failures WHERE username=%s',(args[1],))
        if args[0] == 'reset-totp':
            clear_totp(con,args[1])
            con.execute('DELETE FROM sessions WHERE username=%s',(args[1],))
    print('Done.')


if __name__ == '__main__':
    command(sys.argv[1:])
