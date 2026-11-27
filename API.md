# API de MeshPulse

MeshPulse expone un API HTTP JSON para consultar el estado de la red desde su
propio panel (mapa, gráficas, fichas de nodo). Este documento describe todos los
interfaces programables del proyecto y sirve de base para una futura página de
API dentro de la web.

- **API JSON del panel**: 4 endpoints HTTP descritos en detalle más abajo.
- **Rutas web del panel**: las páginas y formularios HTML que consumen ese API
  (`POST` con CSRF, sesión de navegador).
- **MQTT, el plano de datos**: gateways Meshtastic publican en el broker
  privado; MeshPulse reenvía paquetes a brokers externos según reglas. Es la
  vía de entrada de datos, no un API consultable, y se resume al final.

Base URL: el dominio del panel (por ejemplo `https://meshpulse.dominio.com`).

## Autenticación

No hay claves de API ni tokens Bearer: todos los endpoints salvo `/health`
usan la **sesión de navegador del panel**.

- La sesión se crea en `/login` con usuario y contraseña, y requiere **2FA
  TOTP** obligatorio. Es una cookie de sesión (`Secure`, `HttpOnly`,
  `SameSite=Strict`).
- **Sin sesión válida** no se devuelve un 401 JSON: la respuesta es una
  **redirección 302 a `/login`** (HTML). Un cliente HTTP debe seguir
  redirecciones y detectar ese caso.
- **Roles**:
  - `Administrador` (incluido el administrador principal): acceso completo.
  - `Usuario`: puede usar Grupos, Mensajes y las acciones de su 2FA. Si el
    permiso **«Ver red»** está activo en su cuenta, además puede consultar la
    página Red (`/`), sus Favoritos (`/favoritos`, con su comentario por
    nodo), las fichas de nodo (`/network/nodes/{id}`) y los
    endpoints `/api/nodes`, `/api/positions` y `/api/nodes/{id}/history`;
    en la ficha de nodo sólo ve los paquetes de los canales que tiene asignados;
    los paquetes de texto adicionalmente requieren el permiso **«Leer mensajes»**.
    Las conversaciones PKI de **Mensajes** siempre están aisladas por cuenta. Con el permiso
    **«Generar configuración»** puede abrir
    el generador de equipos (`/equipos`), pero nunca las copias de nodo:
    todo `/equipos/backups` responde **403**. Cualquier otro endpoint,
    incluido `/api/*` no listado arriba, responde **403**.
- Consumir el API desde script implica mantener la misma sesión que un
  navegador: iniciar sesión, resolver el POST del código TOTP y conservar la
  cookie. Si en el futuro se necesita acceso programático se tendría que
  añadir un token dedicado.

## GET /health

Comprobación de estado, **única ruta pública**.

- Autenticación: ninguna.
- Respuesta: `{"status": "ok"}` (HTTP 200) siempre que el proceso responda.

## GET /api/nodes

Lista de todos los nodos conocidos, ordenados por última vez vistos
(descendente).

- Autenticación: sesión con rol administrador, o de usuario con el permiso «Ver red» activo.
- Respuesta: `{"nodes": [<nodo>, ...]}`. En una base de datos aún vacía
  devuelve `{"nodes": []}`.

Campos de cada nodo:

| Campo | Tipo | Descripción |
|---|---|---|
| `node_num` | entero | Identificador numérico interno (clave). |
| `node_id` | texto | Identificador Meshtastic con formato `!xxxxxxxx` (8 hex.), p. ej. `!496ecc1f`. |
| `long_name`, `short_name` | texto o `null` | Nombres del nodo declarados por su firmware. |
| `hardware`, `role`, `firmware` | texto o `null` | Modelo, rol y versión de firmware. |
| `first_seen`, `last_seen` | real (epoch Unix) | Primer y último avistamiento de red. |
| `last_gateway`, `last_channel`, `last_kind` | texto o `null` | Último gateway, canal y tipo de paquete que lo reportaron. |
| `battery_level`, `voltage` | real o `null` | Batería (porcentaje) y tensión. |
| `channel_utilization`, `air_util_tx` | real o `null` | Métricas de ocupación del medio. |
| `uptime_seconds` | entero o `null` | Tiempo encendido. |
| `latitude`, `longitude`, `altitude` | real o `null` | Última posición conocida. |
| `position_time`, `position_precision` | real/entero o `null` | Fecha de la posición y bits de precisión. |
| `rx_snr`, `rx_rssi` | real/entero o `null` | Señal de radio del último paquete. |
| `last_hops_away` | entero o `null` | Saltos del último paquete recibido. |
| `last_hop_gateway`, `last_hop_gateway_name`, `last_hop_at` | texto/real o `null` | Gateway del último salto, su nombre legible y hora. |

Los campos `last_hops_away` y `last_hop_*` provienen del último paquete con
información de saltos; el resto responde a la última telemetría o posición
conocida. Esta vista no incluye la marca de "nodo propio": el panel la añade
sólo en Red y en las fichas de nodo.

Ejemplo:

```json
{
  "nodes": [
    {
      "node_num": 1231502367,
      "node_id": "!496ecc1f",
      "long_name": "Nomada01",
      "short_name": "N01",
      "latitude": 43.36,
      "longitude": -8.41,
      "battery_level": 81,
      "last_seen": 1760000000.5,
      "last_hops_away": 2
    }
  ]
}
```

## GET /api/positions

Historial reciente de posiciones para el mapa interactivo.

- Autenticación: sesión con rol administrador, o de usuario con el permiso «Ver red» activo.
- Respuesta: `{"positions": [<posición>, ...]}`, **máximo 2000** registros
  (últimos primero consultados y luego reordenados en orden cronológico
  ascendente, de más antiguo a más reciente).

Campos de cada posición: `node_num` (entero), `node_id` (texto),
`long_name` (texto o `null`), `received_at` (real, epoch Unix),
`latitude` y `longitude` (real, obligatorios), `altitude` (real o `null`),
`precision_bits` (entero o `null`) y `source` (texto; p. ej.
`POSITION_APP`, `SMART_POSITION` u otra fuente que originó la posición).

## GET /api/nodes/{node_id}/history

Series temporales de un nodo concreto para sus gráficas (ficha del nodo).

- Ruta: `node_id` con formato `!xxxxxxxx` (8 dígitos hexadecimales); cualquier
  otro formato responde **404**.
- Autenticación: sesión con rol administrador, o de usuario con el permiso «Ver red» activo.
- Respuesta: tres series siempre presentes (y vacías si no hay datos):

```json
{
  "telemetry": [ { "device_metrics": { ... }, "received_at": 1760000000.5 } ],
  "signal": [
    { "received_at": 1760000000.5, "rx_snr": -12.5, "rx_rssi": -105 }
  ],
  "positions": [
    { "received_at": 1760000000.5, "latitude": 43.36, "longitude": -8.41,
      "altitude": 90.0, "precision_bits": 17, "source": "POSITION_APP" }
  ]
}
```

- `telemetry`: hasta 500 registros en orden ascendente. Cada elemento una las
  variantes de telemetría descodificadas de Meshtastic (p. ej.
  `device_metrics` con `battery_level`, `voltage`, `channel_utilization`,
  `air_util_tx`, `uptime_seconds`; o `environment_metrics`) más el campo
  `received_at`.
- `signal`: hasta 500 paquetes con métricas de radio (`rx_snr` y/o `rx_rssi` no
  nulos), **excluyendo los paquetes recibidos vía el propio gateway del nodo**
  (no cuentan los rebotes de sí mismo), en orden ascendente.
- `positions`: hasta 1000 posiciones del nodo en orden ascendente, con los
  mismos campos que `/api/positions` (sin `node_id`).

## Tablas y errores

- Todos los endpoints devuelven JSON (`Content-Type: application/json`).
- La base de datos es SQLite y se crea bajo demanda; ante un error interno un
  endpoint responde con sus series/listas vacías en lugar de fallar.
- Si el servidor obliga a un cambio de contraseña (recuperación del
  administrador principal), cualquier endpoint redirige a **`/seguridad`**
  hasta completarlo.

## Rutas web del panel (referencia)

No son API: devuelven HTML o aceptan formularios `POST` con token CSRF y
sesión de navegador. Se listan como referencia de las acciones disponibles y
de los roles que las pueden ejecutar.

| Método | Ruta | Qué hace | Rol |
|---|---|---|---|
| GET/POST | `/login`, `/2fa`, `/2fa/configurar`, `/2fa/recuperacion` | Login con 2FA; entrega códigos de recuperación. | público / semifirmado |
| POST | `/logout` | Cierra la sesión. | todos |
| GET | `/health` | Ver JSON arriba. | público |
| GET | `/` | Panel Red (mapa, nodos observados). | admin o usuario con «Ver red» |
| GET | `/api/nodes`, `/api/positions` | Ver arriba. | admin o usuario con «Ver red» |
| GET | `/api/nodes/{id}/history` | Ver arriba. | admin o usuario con «Ver red» |
| GET | `/activity` | Actividad (últimos 250 paquetes). | admin |
| GET | `/network/nodes/{id}` | Ficha técnica HTML del nodo (usuario: sólo ve paquetes de sus canales; los de texto requieren «Leer mensajes»). | admin o usuario con «Ver red» |
| GET | `/favoritos` | Favoritos de la cuenta actual: nodos marcados con su comentario. | admin o usuario con «Ver red» |
| POST | `/favoritos/{id}/guardar`, `/favoritos/{id}/quitar` | Marca/actualiza (campo `comment`, hasta 200 bytes) o elimina el favorito del nodo; el nodo debe existir en la red observada. Al eliminar una cuenta de usuario se borran sus favoritos. | admin o usuario con «Ver red» |
| GET | `/canales` | Canales: claves PSK. | admin |
| POST | `/channels`, `/channels/{nombre}/delete` | Alta/baja de claves de canal (PSK Base64). | admin |
| GET | `/configuracion` | Ajustes generales, incluido el periodo de retención de datos. | admin |
| POST | `/configuracion/retencion` | Actualiza la retención común de paquetes, posiciones, telemetría y mensajes. | admin |
| GET | `/mqtt` | Página MQTT: credenciales nuevas y activas, y compartición. | admin |
| POST | `/nodes` | Crea credencial MQTT de gateway (limitada a `meshpulse/#`). | admin |
| POST | `/nodes/{usuario}/delete` | Revoca la credencial del gateway. | admin |
| POST | `/nodes/{usuario}/purge` | Elimina por completo un nodo propio: revoca y expulsa su usuario MQTT, borra nodo e históricos locales, asociación manual, favoritos y reglas de compartición. | admin |
| POST | `/mqtt/reglas[/{índice}/eliminar]` | Crea/elimina reenvío a broker externo. | admin |
| GET | `/equipos` | Configurador de equipos (generador de perfil). | admin o usuario con «Generar configuración» |
| GET | `/equipos/backups` | Copias Meshtastic. | admin |
| POST | `/equipos/backups[...]` | Crear/importar/restaurar/borrar backups de nodo. | admin |
| GET | `/grupos` | Mensajería por grupos. | todos |
| POST | `/grupos/{canal}/enviar` | Envía un mensaje al canal publicándolo en el broker (mesh_sender). | todos |
| GET | `/mensajes` | Conversaciones PKI privadas, agrupadas por nodo MQTT vinculado y aisladas por cuenta. | todos |
| POST | `/mensajes/{id}/enviar` | Envía un mensaje PKI de extremo a extremo con la identidad Meshtastic propia de la cuenta. | todos |
| GET | `/usuarios`, `/usuarios/{nombre}` | Gestión de cuentas y fichas. | admin principal |
| POST | `/usuarios[...]` | Crear, permisos, contraseña, 2FA, eliminar cuentas. | admin principal |
| GET | `/seguridad` | Página de seguridad (flujo de cambio forzado y cuentas de usuario). | todos |

Las comprobaciones de rol (`@logged_in`, `@primary_admin`, lista de endpoints
de mensajería) viven en `admin/app.py`.

## MQTT, el plano de datos

Los datos entran por MQTT, no por HTTP:

- **Broker privado** (Mosquitto 2.0): entrada TCP con TLS `8883` pública vía
  Traefik y `1883` interna en Docker. Credenciales de gateway creadas desde
  la página **MQTT** del panel (una por gateway, con ACL limitada al root
  topic).
- **Root topic**: `meshpulse` (los gateways publican en `meshpulse/#`).
- **Reenvío**: según las reglas de compartición, los paquetes ya recibidos se
  copian de MQTT a MQTT hacia brokers públicos (p. ej. `msh/EU_868`), sin
  generar tráfico LoRa adicional y sin compartir mensajes de texto ni PKI.
  En `mqtt.meshtastic.es`, los informes de mapa usan el tópico de compatibilidad
  `/2/e/<canal-público>/!<node-id>` para que Meshview los ingiera; el sobre lleva
  el canal interno `_map`, que no corresponde a ningún canal de radio y hace que
  los gateways lo descarten.
- **Cifrado**: los paquetes mantienen el cifrado del canal de origen; la PSK
  registrada en **Canales** permite a MeshPulse descifrar y archivar.

La configuración de gateways (dominios, puertos, TLS, `OK to MQTT`) está
detallada en el `README.md`.

## Notas de mantenimiento

- Este documento describe el comportamiento real del código; si cambia un
  endpoint en `admin/app.py`, actualizar aquí.
- La versión viva de esta referencia podría publicarse como página del panel
  (p. ej. `/api-docs`) en un futuro desarrollo.
