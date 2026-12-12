FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY miunlock_server ./miunlock_server
ENV MIUNLOCK_HOME=/data PYTHONUNBUFFERED=1
VOLUME /data
ENTRYPOINT ["python", "-m", "miunlock_server"]
CMD ["daemon"]
