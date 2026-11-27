<h1 align="center">MeshPulse</h1>

<p align="center">
  <strong>Consola privada de observabilidad, mensajería y gestión para redes Meshtastic.</strong><br>
  MQTT propio, histórico, mapas, telemetría, configuración de equipos y mensajes PKI en una sola aplicación.
</p>

<p align="center">
  <a href="docs/MANUAL.md">Manual de uso</a> ·
  <a href="#primer-despliegue">Despliegue</a> ·
  <a href="#imágenes-docker">Imágenes Docker</a> ·
  <a href="#operación">Operación</a> ·
  <a href="#configurar-un-nodo-meshtastic">Configurar un nodo</a>
</p>

<p align="center">
  <img src="images/screenshot1.png" alt="Panel principal de MeshPulse con métricas y mapa de nodos" width="100%">
</p>

MeshPulse es un servidor MQTT privado para gateways Meshtastic, desplegado con
Docker sobre una instalación existente de Traefik. Reúne la administración de la
red y sus datos en una interfaz web instalable, adaptada tanto a escritorio como
a móvil.

## Funciones principales

- Mosquitto con autenticación obligatoria, ACL y persistencia.
- MQTT con TLS (`8883`) mediante Traefik y acceso MQTT autenticado sin TLS
  (`1883`) para firmware que no sea compatible con el terminador TLS.
- Panel web para crear, cambiar y revocar credenciales de nodos.
- Generador web de perfiles Meshtastic importables para nodos fijos y móviles.
- Colector continuo con histórico SQLite de todos los paquetes recibidos.
- Decodificación Protobuf de identidad, telemetría, posición y mensajes.
- Panel de estado y mapa con el recorrido de cada nodo.
- Reenvío selectivo por nodo a varios brokers MQTT externos, sin generar tráfico LoRa adicional.
- Acceso de los nodos limitado a `meshpulse/#`.
- Payload cifrado conservado en bruto; sólo el colector conoce las PSK que se añadan desde el panel.

## Un recorrido por la interfaz

<table>
  <tr>
    <td width="50%" align="center">
      <img src="images/screenshot2.png" alt="Actividad MQTT reciente y filtros por tipo de paquete"><br>
      <sub><strong>Actividad MQTT</strong> · Filtrado y consulta de los paquetes recibidos.</sub>
    </td>
    <td width="50%" align="center">
      <img src="images/screenshot3.png" alt="Conversación privada PKI en MeshPulse"><br>
      <sub><strong>Mensajes privados</strong> · Conversaciones PKI cifradas de extremo a extremo.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="images/screenshot4.png" alt="Generador de configuración Meshtastic"><br>
      <sub><strong>Generador de equipos</strong> · Perfiles YAML listos para importar.</sub>
    </td>
    <td width="50%" align="center">
      <img src="images/screenshot5.png" alt="Copias de seguridad de equipos Meshtastic"><br>
      <sub><strong>Backups</strong> · Copias remotas y restauración de configuraciones.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="images/screenshot6.png" alt="Configuración y compartición de canales Meshtastic"><br>
      <sub><strong>Canales</strong> · PSK privadas y QR compatibles con Meshtastic.</sub>
    </td>
    <td width="50%" align="center">
      <img src="images/screenshot7.png" alt="Seguridad, segundo factor y dispositivos recordados"><br>
      <sub><strong>Seguridad</strong> · 2FA, recuperación y dispositivos de confianza.</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="images/screenshot8.png" alt="Administración de usuarios y permisos de MeshPulse" width="75%"><br>
      <sub><strong>Usuarios y permisos</strong> · Acceso por roles, canales e identidad Meshtastic.</sub>
    </td>
  </tr>
</table>

## Documentación

- [Manual de uso completo](docs/MANUAL.md): acceso, navegación, mapas, nodos,
  mensajes, configuración, backups, usuarios y resolución de problemas.
- [Primer despliegue](#primer-despliegue): preparación del servidor y puesta en
  marcha con Docker Compose.
- [Configurar un nodo Meshtastic](#configurar-un-nodo-meshtastic): parámetros
  MQTT, TLS, canales y recomendaciones de cifrado.
- [Operación](#operación): logs, copias de seguridad y mantenimiento habitual.

## Requisitos

- Docker Engine y Docker Compose v2.
- Una red Docker externa de Traefik (por defecto `traefik`).
- Entry point TCP de Traefik para MQTT, por defecto llamado `mqtt`, publicado en el puerto `8883`.
- Entry point HTTPS y resolver ACME existentes (`websecure` y `myresolver` por defecto).
- DNS A/AAAA de ambos dominios apuntando al servidor.
- Puerto TCP `1883` permitido en el firewall si se va a utilizar el acceso sin
  TLS.

En la configuración estática de Traefik debe existir algo equivalente a:

```yaml
entryPoints:
  mqtt:
    address: ":8883"
```

Y el contenedor de Traefik debe publicar `8883:8883`.

## Imágenes Docker

GitHub Actions construye y publica imágenes para `linux/amd64` y `linux/arm64`
en GitHub Container Registry:

- `ghcr.io/educollado/meshpulse-admin:latest`
- `ghcr.io/educollado/meshpulse-collector:latest`
- `ghcr.io/educollado/meshpulse-mqtt:latest`

La etiqueta `latest` sigue la rama principal. Cada publicación genera también
etiquetas para la rama, la versión `vX.Y.Z` y el commit (`sha-xxxxxxx`). Para
usar las imágenes ya construidas en lugar de compilarlas localmente:

```bash
docker compose pull
docker compose up -d --no-build
```

Las variables `MESHPULSE_ADMIN_IMAGE`, `MESHPULSE_COLLECTOR_IMAGE` y
`MESHPULSE_MQTT_IMAGE` permiten fijar otra versión en `.env`. El despliegue con
`./deploy.sh` conserva el comportamiento habitual y reconstruye las imágenes
desde el código fuente.

## Primer despliegue

1. Copia `deploy.env.example` a `deploy.env` y configura host SSH y ruta remota.
2. Revisa el `.env` local. Cambia `ADMIN_PASSWORD`, `SECRET_KEY`, dominios y nombres de Traefik. Genera la clave con `openssl rand -hex 32`.
3. Ejecuta `./deploy.sh`. En el primer despliegue copiará el `.env` local al servidor con permisos `600`.
4. En despliegues posteriores conservará siempre el `.env` que ya exista en el servidor.
5. Abre `https://meshpulse.dominio.com`, inicia sesión y crea una credencial por nodo.

La consola es una aplicación web instalable. En Chrome abre el dominio y usa el icono de instalación de la barra de direcciones, la opción **Instalar MeshPulse** del menú o el botón **Instalar aplicación** que ofrece la propia web cuando el navegador lo permite.

El despliegue nunca sobrescribe el `.env` ni `data/` remotos. Las claves MQTT se guardan como hashes PBKDF2 en `data/mosquitto/passwords`.

El colector guarda cada sobre MQTT original y sus datos normalizados en `data/app/meshpulse.db`. Si todavía no conoce la PSK de un canal conserva igualmente el paquete cifrado. Desde el panel se puede registrar posteriormente una PSK Base64 sin exponerla de nuevo en el navegador.

El histórico se conserva 90 días por defecto. Puede cambiarse con `RETENTION_DAYS` y debe incluirse `data/app/` en las copias de seguridad.

## Compartir con otros brokers MQTT

La página **Compartir** permite elegir `mqtt.meshtastic.es` o `mqtt.meshtastic.org` y crear una regla distinta para cada combinación de nodo y broker. MeshPulse aplica internamente sus valores publicados: puerto `1883`, sin TLS, usuario `meshdev`, contraseña `large4cats` y raíz `msh/EU_868`; estos campos técnicos no se solicitan en la interfaz. Cada regla abre una conexión independiente cuyo `client_id` es el ID Meshtastic del nodo (`!xxxxxxxx`), igual que hace el firmware oficial. El cifrado Protobuf original se conserva (los informes de mapa son públicos y Meshtastic los genera sin cifrar por diseño).

Se pueden autorizar informes de mapa, posición, telemetría, información del nodo e información de vecinos. MeshPulse nunca reenvía mensajes de texto, mensajes directos PKI ni paquetes de nodos que no estén asociados a una credencial propia. Los paquetes repetidos se descartan antes de publicarlos en el destino.

Las publicaciones salientes utilizan QoS 1. El panel sólo contabiliza un paquete
como confirmado cuando el broker responde con `PUBACK`; ponerlo en la cola local
no se considera una entrega. Si no llega la confirmación en 10 segundos, MeshPulse
muestra el error, incrementa el contador «sin PUBACK» y permite reintentar el mismo
paquete.

El informe de mapa es la opción recomendada para servidores públicos. El resto de paquetes conserva el cifrado y el canal de origen, por lo que sólo será legible en un broker cuyos consumidores conozcan la PSK correspondiente. Las credenciales de los destinos se guardan con permisos `600` en `data/app/mqtt-sharing.json` y no vuelven a mostrarse en el navegador.

Esta copia se realiza de MQTT a MQTT y no produce transmisiones LoRa nuevas. El contenedor del colector utiliza una red Docker de salida separada para poder conectar con los brokers remotos.

### Compatibilidad con el mapa de Meshtastic España

`mapa.meshtastic.es` obtiene las posiciones de Meshview. En el broker español,
los informes `MAP_REPORT_APP` reenviados reciben confirmación MQTT pero la
instancia de Meshview no refleja sus coordenadas. Para `mqtt.meshtastic.es`,
MeshPulse transforma por ello la posición aproximada del informe en un
`POSITION_APP` equivalente y lo publica en
`msh/EU_868/2/e/<canal-público>/!<node-id>`. Dentro del sobre se identifica con
el canal reservado `_map`, que no coincide con un canal Meshtastic configurado;
los gateways lo descartan y no genera tráfico LoRa. Los demás destinos conservan
el informe original en el tópico estándar `/2/map/`.

## Configurar un nodo Meshtastic

El broker ofrece los dos modos simultáneamente:

| Modo | Puerto | TLS |
| --- | ---: | --- |
| Protegido por Traefik | `8883` | Sí |
| Compatible con firmware antiguo | `1883` | No |

Utiliza preferentemente TLS. El modo sin TLS está pensado para nodos que no
completan la conexión a través de Traefik; exige igualmente usuario y
contraseña, y las ACL limitan la cuenta a `meshpulse/#`. En este modo las
credenciales y los metadatos MQTT circulan sin cifrar, aunque el payload de los
canales Meshtastic permanece cifrado si `Encryption enabled` está activo. Los
informes de mapa de Meshtastic no forman parte de ese payload cifrado.

| Campo | Valor |
| --- | --- |
| Server address | `mqtt.dominio.com` |
| Port (si la app lo muestra) | `8883` |
| Username / Password | Credencial creada en el panel |
| Root topic | `meshpulse` |
| TLS enabled | Sí |
| Encryption enabled | Sí |
| JSON enabled | No, para conservar todo cifrado |

Activa `uplink_enabled` en cada canal que quieras enviar. Deja `downlink_enabled` desactivado mientras el servidor sólo deba recoger datos. Reinicia el nodo tras cambiarlo.

Con TLS activado, el firmware utiliza `8883` por defecto. En el campo de dirección escribe sólo el dominio, sin `https://` ni `mqtts://`. Si tu versión permite indicar un puerto separado o necesitas incluirlo en la dirección, utiliza `8883` o `mqtt.dominio.com:8883` respectivamente.

Para el modo compatible configura el puerto `1883` y desactiva TLS. Mantén
activados el cifrado Meshtastic y el proxy desactivado si el nodo dispone de su
propia conexión Wi-Fi.

Usa una PSK privada, no la clave pública por defecto. Los gateways que deban intercambiar paquetes por MQTT tienen que compartir el nombre y la PSK del canal.

Activar en **todos los nodos propios** la opción **OK to MQTT** (Ajustes → LoRa →
Avanzado). Es la autorización del emisor para que un gateway pueda reenviar a MQTT
sus paquetes recibidos por LoRa; sin ella el firmware lo prohíbe por diseño
(«DontMqttMeBro»), aunque el gateway los reciba y descifre. Así, un nodo portátil
que envíe sin WiFi/datos aparecerá en MeshPulse en cuanto un nodo con MQTT y
uplink activo lo oiga por radio. Mantén además `uplink_enabled` en los
canales de los nodos que actúen como gateway.

## Operación

```bash
docker compose ps
docker compose logs -f mqtt collector admin
tar -czf meshpulse-backup.tgz .env data/mosquitto data/app
```

Mosquitto recarga las altas y los cambios de contraseña sin reiniciarse. Al revocar o eliminar una credencial, el contenedor MQTT reinicia automáticamente el broker para expulsar también cualquier conexión que ya estuviera abierta.

Desde **MQTT → Credenciales activas** se puede revocar sólo el acceso o usar **Eliminar todo**. Esta segunda opción borra además el nodo observado asociado, sus históricos locales, la asociación manual, los favoritos y sus reglas de compartición externa. La misma acción aparece en la ficha de cada nodo propio y no se puede deshacer.

La cuenta `meshpulse-collector` es interna. Su contraseña aleatoria se crea en `data/mosquitto/collector-password`, no aparece en el panel y no debe configurarse en los nodos.

El administrador principal configurado mediante `ADMIN_USERNAME` y
`ADMIN_PASSWORD` se migra automáticamente a `data/app/web-users.json` al arrancar
(marcado con `primary`), así dispone de las mismas opciones que el resto: puede
configurar su propio ID desde su ficha en **Usuarios**. Una cuenta con
rol **Administrador** tiene acceso completo y puede gestionar usuarios. Una cuenta
de **Usuario** sólo puede entrar en **Grupos**, **Mensajes** y en su página de seguridad,
y únicamente ve y
envía en los canales que se le hayan asignado (con el permiso «Ver red» también
consulta la página **Red** y las fichas de nodo, sólo lectura; marcando además
«Leer mensajes» ve el contenido textual de los paquetes observados; con «Generar
configuración» usa el **Generador de equipos**, sin acceso a los backups). Cada cuenta tiene una
identidad Meshtastic virtual persistente con su propio número de nodo y par de claves PKI. El ID
corto configurado, por ejemplo `EC`, se usa como nombre corto de esa identidad.
Los roles, canales e ID pueden modificarse después desde la ficha del usuario; el
cambio cierra sus sesiones anteriores. Las contraseñas se almacenan con hash en
`data/app/web-users.json`. El administrador principal no puede eliminarse desde la
web ni anular su 2FA desde la web; ambos se recuperan sólo desde el servidor (ver
abajo). Si el registro todavía no existe (modo de emergencia), el acceso usa
`ADMIN_PASSWORD` del entorno.

Todas las cuentas usan obligatoriamente un segundo factor TOTP. En el primer acceso,
MeshPulse muestra un QR compatible con Aegis, Google Authenticator, Microsoft
Authenticator y aplicaciones similares. Tras comprobar el primer código se entregan
diez códigos de recuperación de un solo uso, que sólo se muestran una vez. La
configuración 2FA se guarda con permisos restringidos en `data/app/web-mfa.json`.
Cada usuario puede regenerar sus códigos desde **Usuarios** (sección **Seguridad**),
después de confirmar
un código TOTP vigente. También puede recordar el navegador durante 30 días y
revocar desde ese menú todos los dispositivos recordados. El propietario puede
quitar el 2FA actual de una cuenta secundaria desde **Usuarios**; esto cierra sus
sesiones y obliga a configurar un autenticador nuevo en el siguiente acceso. Para
la cuenta principal también puede sustituir su propio autenticador desde
**Usuarios** (sección **Seguridad**), confirmando antes un código actual. Gracias a
este segundo factor la interfaz HTTPS se publica sin una lista blanca de IP en
Traefik. El límite de diez intentos por cinco minutos sigue protegiendo tanto la
contraseña como el segundo factor.

### Recuperación de emergencia del administrador principal

Si se pierde la contraseña o el segundo factor del administrador principal, se
recupera desde la consola del servidor, nunca desde la web:

```bash
docker exec meshpulse-admin python /app/recover_admin.py status
docker exec meshpulse-admin python /app/recover_admin.py reset-password
docker exec meshpulse-admin python /app/recover_admin.py reset-password --password NUEVA
docker exec meshpulse-admin python /app/recover_admin.py disable-2fa
```

`reset-password` genera una contraseña temporal si no se indica una y deja la
cuenta con cambio de contraseña obligatorio: al entrar en la web se pedirá una
contraseña nueva antes de poder usarla. `disable-2fa` obliga a configurar un
autenticador nuevo en el siguiente acceso. Toda operación queda registrada con
fecha UTC, usuario y acción en `data/app/admin-recovery.log` (permisos `600`). El
script se niega a ejecutarse si detecta un entorno web (CGI): el acceso físico al
servidor es el único mecanismo de recuperación, y quien lo tiene ya compromete la
seguridad de la máquina.

Desde **Grupos** se puede responder a los canales configurados. MeshPulse publica el
mensaje protobuf cifrado con la PSK del canal bajo la identidad Meshtastic persistente
de la cuenta web. Para que llegue a LoRa debe haber al menos un nodo
conectado al broker con `downlink_enabled` activo en ese canal y
`lora.ignore_mqtt: false`. La web limita los mensajes a 200 bytes y un envío cada
cinco segundos por usuario.

Desde **Mensajes** se muestran los nodos vinculados a credenciales MQTT y se puede
abrir una conversación privada con cada uno, con una disposición similar a **Grupos**.
Cada cuenta puede crear y asociar sus propias credenciales desde **Nodos**. Los
usuarios sólo ven esos nodos tanto en esta sección como en **Mensajes**, y las rutas
de gestión impiden cambiar, revocar o asociar credenciales ajenas. El administrador
ve y gestiona todas las credenciales, incluidas las antiguas que aún no tienen un
propietario asignado, y puede asignar o reasignar cada nodo a cualquier usuario.
La mensajería ya no aparece dentro de la ficha técnica del nodo. Cada cuenta web dispone de una identidad Meshtastic
persistente con un par X25519 propio. El contenido se cifra de extremo a extremo
con AES-256-CCM para la clave pública del destinatario y se publica en el canal
especial `PKI`; no se pide una PSK en el formulario. MeshPulse anuncia previamente
la identidad virtual por el último canal compartido conocido para que el nodo pueda
asociar su clave pública. El nodo debe haber publicado una clave pública, estar
conectado al broker, tener algún downlink activo y `lora.ignore_mqtt: false`.

Las respuestas PKI dirigidas a una identidad virtual se descifran en el colector y
se guardan únicamente en la conversación privada de esa cuenta. Las claves privadas
viven con permisos `600` en `data/app/mesh-sender.json` y se eliminan al borrar la
cuenta web.

Prueba de publicación:

```bash
mosquitto_pub -h mqtt.dominio.com -p 8883 \
  -u NODO -P CONTRASENA -t meshpulse/prueba -m hola \
  --capath /etc/ssl/certs
```

Una publicación fuera de `meshpulse/#` será rechazada.
