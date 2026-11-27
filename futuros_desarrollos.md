

# Futuros desarrollos

Este documento recoge ideas pendientes para MeshPulse. Cuando una función esté implementada, probada y desplegada, se eliminará de esta lista.

## Telemetría local de radio mediante MQTT

Reevaluar esta función cuando una versión estable del firmware publique oficialmente
`local_stats` por MQTT. Hasta entonces MeshPulse no mantendrá código específico,
gráficas ni solicitudes MQTT→LoRa para esos datos.

## Enviar mensajes privados a otros nodos desde la web

Permitir elegir un nodo propio conectado a MQTT como transmisor y enviar desde MeshPulse un mensaje directo a cualquier otro nodo Meshtastic conocido.

### Comportamiento esperado

- Mostrar una pantalla o conversación de mensajes privados independiente de los grupos.
- Permitir elegir el nodo propio que actuará como remitente y gateway MQTT.
- Permitir seleccionar el destinatario entre los nodos observados o introducir manualmente su identificador `!xxxxxxxx`.
- Mostrar el nombre, identificador y última actividad del destinatario para evitar errores de selección.
- Mantener conversaciones separadas por nodo transmisor y destinatario.
- Guardar los mensajes enviados y recibidos durante 90 días.
- Mostrar estados diferentes: pendiente, publicado en MQTT, transmitido por el gateway, confirmado, rechazado o sin confirmación.
- Evitar envíos duplicados y limitar la frecuencia para proteger el tiempo de aire LoRa.

### Implementación que debe estudiarse

- Utilizar el downlink MQTT para ordenar al nodo seleccionado que genere el mensaje directo con su propia identidad.
- En nodos compatibles con JSON MQTT, enviar `type: sendtext`, el número decimal del gateway en `from` y el número decimal del destinatario en `to`.
- Hacer que el nodo real construya el paquete para que pueda aplicar correctamente PKI, firma, cifrado y claves privadas que no deben salir del dispositivo.
- No intentar suplantar al nodo generando en el servidor un paquete PKI firmado: MeshPulse no debe almacenar la clave privada del dispositivo.
- Estudiar cómo relacionar los ACK/NAK y paquetes de enrutamiento recibidos con el mensaje original para actualizar su estado.
- Usar una credencial MQTT interna y una ruta POST protegida mediante sesión, CSRF, validación y control de frecuencia.
- Para firmwares sin JSON MQTT, estudiar una alternativa compatible que conserve la identidad y el cifrado de extremo a extremo del nodo remitente.

### Consideraciones

- Un mensaje directo también genera tráfico LoRa y puede necesitar retransmisiones para alcanzar al destinatario.
- Publicar correctamente en MQTT no demuestra que el destinatario lo haya recibido.
- La confirmación depende del firmware, la configuración, la ruta disponible y de que el destinatario pueda responder.
- Para mensajes PKI, el nodo transmisor debe conocer la clave pública del destinatario.
- Si la clave pública no está disponible, debe mostrarse una explicación clara y no degradar silenciosamente la privacidad del mensaje.

### Criterio para retirar este pendiente

Eliminar esta sección cuando el envío privado esté implementado, probado con cifrado y confirmaciones reales entre al menos dos nodos, tenga pruebas automatizadas y esté desplegado en producción.
