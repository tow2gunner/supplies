FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir Flask==3.1.3 gunicorn==27.0.1 'psycopg[binary]==3.3.11' requests==2.34.2 python-barcode==0.16.1 pillow==13.0.0 XlsxWriter==3.3.8 segno==1.6.6 cryptography==51.0.1
COPY accounts.py app.py index.html signin.html ./
USER 65534
CMD ["gunicorn","--no-control-socket","--threads","6","-b","0.0.0.0:8000","app:app"]

