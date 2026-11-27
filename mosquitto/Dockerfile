FROM eclipse-mosquitto:2.0

COPY --chown=mosquitto:mosquitto --chmod=0600 mosquitto.conf /mosquitto/config/mosquitto.conf
COPY --chown=mosquitto:mosquitto --chmod=0600 acl /mosquitto/config/acl
COPY entrypoint.sh /usr/local/bin/meshpulse-mosquitto
RUN chmod 0755 /usr/local/bin/meshpulse-mosquitto

USER root
ENTRYPOINT ["/usr/local/bin/meshpulse-mosquitto"]
