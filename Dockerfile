FROM python@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir --require-hashes -r /app/requirements.txt
COPY bridge.py pipeline.py live.py native_backend.py first_page.py /app/
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "/app/bridge.py"]
CMD ["serve"]
