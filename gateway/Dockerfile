FROM python@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pipeline.py /app/
COPY gateway/__init__.py gateway/adapter.py gateway/server.py /app/gateway/
COPY native/native.js native/native.css native/original.mjs /app/gateway/assets/
COPY native/pdfjs/ /app/gateway/assets/pdfjs/
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "gateway.server"]
