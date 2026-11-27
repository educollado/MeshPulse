FROM python:3.13-alpine3.21

WORKDIR /app
RUN apk add --no-cache su-exec
RUN addgroup -g 1883 meshpulse && adduser -D -u 1883 -G meshpulse meshpulse
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY decoder.py storage.py forwarder.py ack_sender.py relink.py collector.py ./
COPY --chmod=0755 entrypoint.sh /usr/local/bin/meshpulse-collector

ENTRYPOINT ["/usr/local/bin/meshpulse-collector"]
