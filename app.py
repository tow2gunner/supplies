import io, re, math, base64
from datetime import date
from urllib.parse import urlparse
import requests, psycopg, barcode
from barcode.writer import ImageWriter
from psycopg.types.json import Jsonb
from PIL import Image
from flask import Flask, request, send_file, abort, jsonify

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 65536

def db():
    return psycopg.connect('host=db user=postgres dbname=postgres')

def seed():
    data = dict(container={}, site={}, location={}, category={}, unit={}, product={}, lot={})
    for kind, names in [
        ('category','Food / Home canned|Food / Canned goods|Food / Dry goods|Food / Frozen|Food / Water|Food / Other|Supplies / Equipment|Supplies / Fuel|Supplies / Pellets|Supplies / Hardware|Supplies / Batteries|Supplies / Lighting|Supplies / Other'),
        ('unit','each|jar|can|bottle|bag|case|box|pack|roll|sheet|pair|dozen|container|g|kg|mg|lb|oz|ton|tonne|mL|L|US gal|Imp gal|US fl oz|US qt|US pt|Imp fl oz|Imp qt|Imp pt|cup|tbsp|tsp|mm|cm|m|km|in|ft|yd|sq ft|m²|ft³|m³')]:
        for i,name in enumerate(names.split('|'),1):
            data[kind][kind[0].upper()+str(i).zfill(6)] = {'name':name}
    return data

with db() as con:
    con.execute('''create table if not exists inventory(id int primary key, rev int, data jsonb);
    create table if not exists events(rev int primary key, stamp timestamptz default now(), entry jsonb);
    create table if not exists photos(code text primary key, picture bytea)''')
    con.execute('insert into inventory values(1,0,%s) on conflict do nothing',(Jsonb(seed()),))

import accounts
from flask import g
accounts.register(app,db)

@app.get('/')
def home():
    return send_file('index.html' if g.stage=='ready' else 'signin.html')

@app.get('/state')
def state():
    with db() as con:
        rev,data = con.execute('select rev,data from inventory where id=1').fetchone()
        data.setdefault('container',{})
        return dict(rev=rev,me=g.username,isAdmin=g.admin,**data)

@app.get('/events')
def events():
    with db() as con:
        return jsonify([dict(time=t.isoformat(),**v) for t,v in con.execute('select stamp,entry from events order by rev desc')])

def check(ok,msg='Invalid entry'):
    if not ok:
        abort(400,msg)

@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(409)
@app.errorhandler(429)
def invalid(e):
    return e.description,e.code,{'Content-Type':'text/plain'}

def whole(x):
    n=int(x or 0)
    check(0<=n<=1000000000,'Enter a whole number for cases and case size.')
    return n

def packed(v):
    size=whole(v.get('caseSize'))
    cases=whole(v.get('cases'))
    check(size!=1 and (not cases or size>=2),'Enter at least two units per case.')
    loose=float(v['qty'] or 0)
    check(loose>=0 and round(loose,6)==loose,'Invalid loose quantity')
    v.update(caseSize=size,cases=cases,qty=number(round(cases*size+loose,6)))

def number(value):
    n=float(value)
    check(math.isfinite(n) and 0<n<=1e9 and round(n,6)==n,'Use a positive amount with up to six decimal places')
    return n

def photo(url):
    if urlparse(url).hostname != 'images.openfoodfacts.org' or not url.startswith('https://'):
        return
    try:
        with requests.get(url,timeout=5,stream=True,allow_redirects=False) as r:
            if r.status_code!=200: return
            im=Image.open(io.BytesIO(r.raw.read(4000000)))
            if im.width*im.height>16000000: return
            im.thumbnail((600,600))
            out=io.BytesIO()
            im.convert('RGB').save(out,'JPEG')
            return out.getvalue()
    except Exception:
        return

@app.get('/photo/<code>')
def picture(code):
    with db() as con:
        row=con.execute('select picture from photos where code=%s',(code,)).fetchone()
        if not row: abort(404)
        return send_file(io.BytesIO(row[0]),mimetype='image/jpeg')

@app.get('/lookup/<code>')
def lookup(code):
    check(re.fullmatch('[0-9]{8,14}',code))
    try:
        r=requests.get('https://world.openfoodfacts.org/api/v2/product/'+code+'.json',
            params={'fields':'product_name,brands,quantity,generic_name,serving_size,nutriments,image_front_small_url,ingredients_text,allergens'},
            headers={'User-Agent':'SuppliesHome/1.0 (personal inventory)'},timeout=7)
        p=r.json().get('product') or {}
        if not p: return {}
        nutrients=p.get('nutriments',{})
        return dict(name=p.get('product_name'),brand=p.get('brands'),size=p.get('quantity'),
            description=p.get('generic_name'),serving=p.get('serving_size'),
            calories=nutrients.get('energy-kcal_serving'),image=p.get('image_front_small_url'),
            notes='\n'.join(filter(None,[p.get('ingredients_text'),p.get('allergens')])),
            nutrition=', '.join(k+' '+str(nutrients[k+'_serving'])+' g' for k in
            ['fat','carbohydrates','sugars','proteins','fiber','sodium'] if k+'_serving' in nutrients))
    except Exception:
        return {},502

@app.get('/label/<code>')
def label(code):
    check(re.fullmatch('(?:[PLB]|CS)[0-9]+',code))
    out=io.BytesIO()
    barcode.get('code128',code,writer=ImageWriter()).write(out,{'module_width':0.42,'module_height':12,'quiet_zone':5})
    out.seek(0)
    return send_file(out,mimetype='image/png',download_name=code+'.png')

fields=dict(container='name location',site='name',location='site name parent level',category='name',unit='name',
 product='name upc category unit brand size description serving calories nutrition notes minimum capacity image short caseSize',
 lot='product location container qty purchased expires made batch method cost notes cases caseSize')

@app.post('/save')
def save():
    check(request.is_json and request.headers.get('X-Supplies')=='1')
    payload=request.get_json()
    try:
        kind=payload['kind']
        action=payload['action']
        code=payload.get('id','')
        check(kind in fields and action in ['Add','Change','Delete','Move','Consume'])
        v={k:str(payload.get('values',{}).get(k,'')).strip() for k in fields[kind].split()}
        pic=photo(v['image']) if v.get('image') else None
        with db() as con:
            rev,d=con.execute('select rev,data from inventory where id=1 for update').fetchone()
            if rev!=payload['rev']: abort(409,'Inventory changed. Reload before saving.')
            d.setdefault('container',{})
            table=d[kind]
            boxes=d['container']
            prefix='CS' if kind=='container' else 'B' if kind=='lot' else kind[0].upper()
            def new_id():
                return prefix+str(1000+rev+1).zfill(6)
            prev=table.get(code)
            extra={}
            if action=='Add':
                check(not code)
                code=new_id()
            else:
                check(prev,'Record no longer exists')
            if action=='Delete':
                check(not any(row.get(kind)==code for rows in d.values() for row in rows.values()),'Still in use. Move or remove dependent records first.')
                if kind=='location':
                    check(not any(r.get('parent')==code for r in table.values()),'Remove child locations first.')
                del table[code]
            elif action in ['Move','Consume']:
                check(kind=='lot')
                size=prev.get('caseSize',0)
                v['caseSize']=size
                packed(v)
                q=v['qty']
                check(v['cases']<=prev.get('cases',0),'Not enough sealed cases.')
                check(q<=prev['qty'],'Insufficient stock')
                left=round(prev['qty']-q,6)
                remaining=min(prev.get('cases',0)-v['cases'],int(left//size)) if size else 0
                if left: table[code]=dict(prev,qty=left,cases=remaining)
                else: del table[code]
                extra.update(quantity=q,cases=v['cases'])
                if action=='Move':
                    check(v['location'] in d['location'] and (v['location'],v['container'])!=(prev['location'],prev.get('container','')),'Choose a different location or container')
                    if v['container']:
                        check(boxes.get(v['container'],{}).get('location')==v['location'],'Container is elsewhere')
                    dest=new_id() if left else code
                    table[dest]=dict(prev,qty=q,cases=v['cases'],container=v['container'],location=v['location'])
                    extra.update(destination=dest,moved=table[dest])
            else:
                for key in ('site','location','category','product','unit'):
                    if key in v: check(v[key] in d[key],'Choose a valid '+key)
                if kind=='lot':
                    if prev: v['container']=prev.get('container','')
                    if v['container']:
                        check(boxes.get(v['container'],{}).get('location')==v['location'],'Container is elsewhere')
                    packed(v)
                    for k in ('purchased','made','expires'):
                        if v[k]: date.fromisoformat(v[k])
                    if prev: check(all(v[k]==prev[k] for k in ['location','product']),'Use Move to change locations')
                    if v['cost']: check(0<=float(v['cost'])<=1e9)
                else:
                    if kind=='container':
                        v['name']=v['name'] or code
                        if prev and prev['location']!=v['location']:
                            extra['lots']=[i for i,l in d['lot'].items() if l.get('container')==code]
                            for i in extra['lots']: d['lot'][i]['location']=v['location']
                            action='Move'
                    check(v['name'],'Name required')
                    check(not any(i!=code and row['name'].casefold()==v['name'].casefold() and row.get('site')==v.get('site') and row.get('parent','')==v.get('parent','') for i,row in table.items()),'Name already exists here. Include package size if needed.')
                    if kind=='location':
                        level=v['level'] or 'area'
                        v['level']=level
                        parent=v['parent']
                        if prev:
                            check((level,parent,v['site'])==(prev.get('level','area'),prev.get('parent',''),prev['site']),'Rename in place or move the stock first.')
                        if level=='area':
                            check(not parent,'Areas belong directly to a site.')
                        else:
                            check(level in ('rack','floor','shelf'),'Invalid storage type')
                            r=table.get(parent)
                            expected='rack' if level=='shelf' else 'area'
                            check(r and r['site']==v['site'] and r.get('level','area')==expected,'Choose a parent '+expected+' at this site.')
                    if kind=='product':
                        v['caseSize']=whole(v['caseSize'])
                        check(v['caseSize']!=1,'Enter at least two units per case.')
                        if v['upc']:
                            check(re.fullmatch('[0-9]{4,20}',v['upc']),'Enter a numeric barcode')
                            check(not any(i!=code and p['upc']==v['upc'] for i,p in table.items()),'Barcode already registered')
                        for k in ['minimum','calories']:
                            if v[k]: check(0<=float(v[k])<=1e9)
                        if prev and prev['unit']!=v['unit']:
                            check(not any(l['product']==code for l in d['lot'].values()),'Cannot change units with stock on hand')
                        v.pop('image')
                        v['photo']=bool(pic or (prev and prev.get('photo')))
                        if pic: con.execute('insert into photos values(%s,%s) on conflict(code) do update set picture=excluded.picture',(code,pic))
                table[code]=v
            entry=dict(kind=kind,action=action,id=code,before=prev,after=table.get(code),**extra,
                source=request.headers.get('X-Real-IP',request.remote_addr),operator=g.username,reason=str(payload.get('reason',''))[:500])
            con.execute('insert into events(rev,entry) values(%s,%s)',(rev+1,Jsonb(entry)))
            con.execute('update inventory set rev=rev+1,data=%s where id=1',(Jsonb(d),))
            return dict(id=code)
    except (ValueError,KeyError,TypeError,AttributeError):
        abort(400,'Check the supplied fields and dates')



# Product labels use the same permanent IDs as the scanner.
@app.post('/labels')
def labels():
    check(request.is_json and request.headers.get('X-Supplies')=='1')
    data=request.get_json()
    with db() as con:
        rev,d=con.execute('select rev,data from inventory where id=1').fetchone()
    if data.get('rev')!=rev: abort(409,'Inventory changed. Refresh before exporting.')
    fmt=data.get('format')
    check(fmt in ('xlsx','csv'))
    items=data.get('items')
    if isinstance(data.get('products'),list):
        items=[[i,'EA',0,1] for i in dict.fromkeys(data['products']) if i in d['product']]
    check(isinstance(items,list) and 0<len(items)<=max(1000,len(d['product'])),'Select 1 to 1000 labels per export.')
    jobs=[]
    for row in items:
        check(isinstance(row,list) and len(row)==4)
        code,unit,size,copies=row
        if isinstance(code,str) and code in d.get('container',{}):
            check(type(copies) is int and 1<=copies<=1000)
            jobs.append((code,None,d['container'][code]['name'][:100],code+'   CS',copies))
            continue
        check(isinstance(code,str) and code in d['product'])
        prod=d['product'][code]
        check(type(copies) is int and 1<=copies<=1000 and unit in ('EA','CS'))
        check(type(size) is int and (unit=='EA' or 2<=size<=1000000000))
        u=d['unit'][prod['unit']]['name']
        u='EA' if u.lower() in ('ea','each') else u.upper()
        caption=code+'   '+('CS x '+str(size)+' '+u if unit=='CS' else u)
        title=(prod.get('short') or prod['name'])[:100]
        bits=None
        jobs.append((code,bits,title,caption,copies))
    total=sum(j[-1] for j in jobs)
    check(total<=max(1000,len(d['product'])),'Reduce the export to 1000 labels or fewer.')
    out=io.BytesIO()
    if fmt in ('xlsx','csv'):
        import csv, xlsxwriter
        rows=[['Description','BarcodeText','Barcode','Unit']]
        for code,_,title,caption,copies in jobs:
            rows.extend([[title,code,code,caption.split('   ',1)[1]]]*copies)
        if fmt=='xlsx':
            with xlsxwriter.Workbook(out,{'in_memory':True,'strings_to_formulas':False,'strings_to_urls':False}) as book:
                sheet=book.add_worksheet('Labels')
                sheet.set_column(0,0,38)
                sheet.set_column(1,3,20)
                for i,row in enumerate(rows):
                    sheet.write_row(i,0,row)
            mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        else:
            text=io.StringIO()
            writer=csv.writer(text)
            for row in rows:
                writer.writerow(["'"+v if v.lstrip().startswith(('=','+','-','@')) else v for v in row])
            out.write(text.getvalue().encode('utf-8-sig'))
            mime='text/csv'
        out.seek(0)
        return send_file(out,as_attachment=True,download_name='labels.'+fmt,mimetype=mime)
