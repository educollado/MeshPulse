FROM python:3.13-alpine3.21

WORKDIR /app
RUN apk add --no-cache mosquitto
RUN addgroup -g 1883 meshpulse && adduser -D -u 1883 -G meshpulse meshpulse
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py ./
COPY node_backup.py ./
COPY mesh_sender.py ./
COPY --chmod=0644 recover_admin.py ./
COPY templates ./templates
COPY static ./static

EXPOSE 8000
USER meshpulse
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--timeout", "180", "--workers", "2", "--threads", "4", "--access-logfile", "-", "app:app"]
