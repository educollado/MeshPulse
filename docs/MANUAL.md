# Manual de uso de MeshPulse

Este manual explica el uso diario de MeshPulse desde la interfaz web. La
instalación, las variables de entorno y la administración del despliegue se
documentan en el [README principal](../README.md).

## Índice

1. [Acceso y primer inicio de sesión](#1-acceso-y-primer-inicio-de-sesión)
2. [Navegación](#2-navegación)
3. [Consultar la red](#3-consultar-la-red)
4. [Trabajar con nodos](#4-trabajar-con-nodos)
5. [Mensajes de grupo y privados](#5-mensajes-de-grupo-y-privados)
6. [Credenciales MQTT](#6-credenciales-mqtt)
7. [Configurar un equipo](#7-configurar-un-equipo)
8. [Copias de seguridad](#8-copias-de-seguridad)
9. [Canales y brokers externos](#9-canales-y-brokers-externos)
10. [Usuarios, permisos y seguridad](#10-usuarios-permisos-y-seguridad)
11. [Instalar la aplicación](#11-instalar-la-aplicación)
12. [Resolución de problemas](#12-resolución-de-problemas)

## 1. Acceso y primer inicio de sesión

1. Abre el dominio HTTPS de MeshPulse en un navegador moderno.
2. Introduce el usuario y la contraseña que te haya facilitado el
   administrador.
3. En el primer acceso, escanea el QR con una aplicación TOTP como Aegis,
   Google Authenticator o Microsoft Authenticator.
4. Escribe el código de seis cifras para confirmar el segundo factor.
5. Guarda los diez códigos de recuperación en un lugar seguro. Se muestran una
   sola vez y cada uno sólo puede utilizarse una vez.

Puedes marcar el navegador como dispositivo de confianza durante 30 días. No lo
hagas en equipos compartidos. Si pierdes el teléfono, usa un código de
recuperación o solicita al administrador que reinicie el 2FA de tu cuenta.

El punto de la cabecera indica el estado general del colector:

- **COLECTOR ACTIVO**: MeshPulse está conectado a MQTT y procesando datos.
- **COLECTOR EN ESPERA**: el panel funciona, pero el colector no está conectado
  o todavía no ha publicado su estado.

## 2. Navegación

La cabecera agrupa las funciones en cuatro menús:

| Menú | Contenido |
| --- | --- |
| **Red** | Mapa y red, favoritos y actividad reciente. |
| **Mensajes** | Conversaciones de grupo y mensajes privados PKI. |
| **Nodos** | Credenciales propias, generador de equipos y backups. |
| **Administración** | Canales, compartición MQTT, seguridad, ajustes y usuarios. |

Las opciones visibles dependen del rol y de los permisos de la cuenta. En móvil,
los mismos menús aparecen en la barra superior y se abren como paneles
desplegables.

## 3. Consultar la red

### Mapa y estado general

La página **Red → Mapa y red** muestra:

- Total de paquetes y actividad de las últimas 24 horas.
- Número de posiciones conocidas y hora de la última recepción.
- Nodos sobre el mapa, con su última posición disponible.
- Nodos propios observados y el inventario general de nodos.

Usa **Filtrar nodos** para ocultar o mostrar elementos concretos. **Actualizar**
vuelve a consultar las posiciones sin recargar toda la página. Puedes arrastrar
el mapa, usar la rueda o los controles de zoom y pulsar un nodo para abrir su
ficha.

La tabla **Nodos observados** permite:

- Buscar por nombre, ID, hardware o canal.
- Ordenar pulsando los títulos de columna.
- Consultar última recepción, saltos, batería, radio, posición y tipo de paquete.
- Abrir la ficha completa pulsando el nombre del nodo.

### Actividad reciente

En **Red → Actividad** aparecen los paquetes más recientes. El selector **Tipo
de mensaje** permite aislar posiciones, telemetría, información de nodo,
mensajes, vecinos y otros tipos de paquete. Pulsa el nombre de un nodo para ir a
su ficha.

### Favoritos

Desde la ficha de un nodo puedes escribir un comentario y pulsar **Guardar** para
añadirlo a **Red → Favoritos**. Los favoritos pertenecen a la cuenta actual y no
se comparten con otros usuarios. Pulsa **Quitar** para eliminarlos.

## 4. Trabajar con nodos

La ficha de un nodo reúne:

- Identidad, hardware y última recepción.
- Posición actual y recorrido almacenado.
- Batería, voltaje, señal, canal, saltos, utilización y tiempo activo.
- Gráficas históricas por día, semana, mes o todo el periodo conservado.
- Información de vecinos cuando el nodo la publica.
- Lista cronológica de paquetes recibidos.

La señal SNR y RSSI sólo tiene sentido cuando existe una recepción LoRa. Si el
propio nodo ha publicado directamente por MQTT, MeshPulse lo indica como ruta
propia y no inventa una medición de radio.

En los nodos asociados a una credencial propia, los administradores pueden usar
**Eliminar nodo por completo**. Esta acción borra la credencial, el histórico
local, favoritos, asociaciones y reglas de compartición; no se puede deshacer.

## 5. Mensajes de grupo y privados

### Grupos

En **Mensajes → Grupos** selecciona un canal en la columna lateral, escribe el
texto y pulsa **Enviar**. MeshPulse cifra el mensaje con la PSK del canal y lo
publica usando la identidad Meshtastic de tu cuenta.

Para que el mensaje llegue a la malla LoRa debe existir al menos un gateway:

- Conectado al broker de MeshPulse.
- Con `downlink_enabled` activo en ese canal.
- Con `lora.ignore_mqtt` desactivado.

El límite es de 200 bytes y se aplica una espera mínima de cinco segundos entre
envíos por usuario.

### Privados

En **Mensajes → Privados** selecciona un nodo y abre su conversación. Los
mensajes enviados aparecen alineados a la derecha y los recibidos a la
izquierda.

Los privados utilizan PKI y cifrado de extremo a extremo. Para que estén
disponibles, el nodo de destino debe:

- Estar vinculado a una credencial MQTT visible para tu cuenta.
- Haber anunciado una clave pública.
- Estar conectado al broker y tener downlink activo.
- Permitir el tráfico MQTT hacia LoRa.

MeshPulse anuncia primero la identidad virtual de la cuenta por un canal
compartido conocido. Las respuestas se guardan únicamente en la conversación de
la cuenta destinataria.

## 6. Credenciales MQTT

En **Nodos → Mis nodos** puedes crear una credencial para cada equipo que vaya a
conectarse al broker.

1. Escribe un nombre de usuario MQTT identificable.
2. Genera o introduce una contraseña robusta.
3. Crea la credencial y guárdala en el nodo.
4. Si el nodo ya aparece en la red, usa **Asociar nodo observado** para vincular
   su ID Meshtastic.

Desde la misma lista puedes cambiar la contraseña, modificar la asociación o
revocar la credencial. Un usuario normal sólo gestiona los nodos asignados a su
cuenta; un administrador puede verlos todos y reasignar su propietario.

La revocación elimina únicamente el acceso MQTT. **Eliminar todo** también borra
el nodo asociado y sus datos locales.

## 7. Configurar un equipo

En **Nodos → Configurar equipo**, el generador crea un perfil YAML listo para la
CLI de Meshtastic.

1. Define nombre largo, nombre corto, rol y tipo de uso.
2. Indica si tiene GPS y si utilizará posición fija o inteligente.
3. Configura radio, región y parámetros de emisión.
4. Selecciona Wi-Fi, MQTT y los canales que debe utilizar.
5. Revisa el resumen y descarga el YAML.

Las contraseñas introducidas se mantienen en el navegador durante la generación
y no se almacenan en el servidor. Revisa siempre el perfil antes de aplicarlo a
un equipo que ya esté funcionando.

Para los canales, **Uplink** permite enviar paquetes hacia MQTT y **Downlink**
permite que el nodo reciba desde MQTT. Activa downlink sólo en los gateways que
deban retransmitir mensajes hacia LoRa.

## 8. Copias de seguridad

En **Nodos → Backups** existen dos flujos:

- **Backup desde el servidor**: conecta con un nodo accesible por IP, descarga
  su configuración y la guarda en MeshPulse.
- **Guardar un backup local**: sube un YAML exportado previamente desde la CLI.

Las copias aparecen agrupadas por nodo. Desde cada entrada puedes descargar,
restaurar o eliminar el archivo. Antes de restaurar, confirma que la copia
pertenece al equipo correcto: una restauración puede sustituir módulos, canales,
posición y parámetros de radio.

## 9. Canales y brokers externos

### Canales privados

En **Administración → Canales** añade el nombre y la PSK Base64 de los canales
que MeshPulse deba descifrar. La clave no vuelve a mostrarse después de guardarla.
Si se añade después de recibir paquetes, los sobres cifrados anteriores siguen
conservados en el histórico.

La sección **Compartir canales** genera un QR para importar en la aplicación
Meshtastic. Selecciona los canales, cuál será el principal y sus permisos de
uplink, downlink y posición. Importar el QR sustituye la lista de canales del
equipo, por lo que conviene revisar la selección antes de escanearlo.

### Compartir por MQTT

En **Administración → Compartir por MQTT** se crean reglas por nodo y destino.
Puedes autorizar informes de mapa, posición, telemetría, información del nodo e
información de vecinos. MeshPulse no reenvía mensajes de texto ni privados PKI.

Cada regla muestra su estado y sus contadores. Una publicación sólo se considera
entregada cuando el broker remoto confirma el `PUBACK`.

## 10. Usuarios, permisos y seguridad

### Usuarios

En **Administración → Usuarios**, un administrador puede crear cuentas y abrir
su ficha para configurar:

- Rol de administrador o usuario.
- Canales que puede consultar y utilizar.
- Permiso para ver la red, leer mensajes o generar configuraciones.
- Nombre corto de su identidad Meshtastic virtual.
- Cambio de contraseña, reinicio de 2FA o eliminación de la cuenta.

Modificar credenciales o permisos cierra las sesiones anteriores de esa cuenta.
El administrador principal no se puede eliminar desde la web.

### Seguridad de la cuenta

En **Administración → Seguridad** puedes:

- Regenerar códigos de recuperación después de confirmar un TOTP.
- Olvidar todos los navegadores recordados.
- Sustituir el autenticador 2FA actual.

Regenerar códigos invalida los anteriores. Al sustituir el autenticador se
cerrarán las demás sesiones y deberás completar de nuevo la configuración.

## 11. Instalar la aplicación

MeshPulse es una PWA. En Chrome, Edge y navegadores compatibles puedes instalarla
desde el icono de la barra de direcciones, desde el menú del navegador o desde el
botón **Instalar aplicación** cuando aparezca. La aplicación instalada utiliza el
mismo usuario, 2FA y permisos que la versión web.

## 12. Resolución de problemas

### El colector está en espera

- Comprueba que los contenedores MQTT y collector estén saludables.
- Revisa usuario, contraseña y dirección del broker interno.
- Consulta los logs del colector desde el servidor.

### El nodo no aparece

- Confirma que la credencial MQTT sea correcta y no esté revocada.
- Verifica el tópico raíz `meshpulse`.
- Activa uplink en al menos un canal.
- Reinicia el nodo después de cambiar MQTT.
- Si llega por otro gateway LoRa, activa **OK to MQTT** en el nodo emisor.

### Hay datos, pero no posición

- Comprueba que el nodo publique posición y tenga GPS o posición fija.
- Verifica que el canal correspondiente tenga uplink.
- Revisa los filtros del mapa.

### No se puede enviar a LoRa

- Debe existir un gateway conectado con downlink en el canal.
- `lora.ignore_mqtt` debe estar desactivado.
- El canal y su PSK deben coincidir en MeshPulse y en el gateway.

### No aparecen mensajes privados

- El nodo debe publicar una clave pública válida.
- La credencial debe estar asociada al nodo correcto.
- El nodo debe estar conectado y admitir downlink.
- Debe existir al menos un canal compartido para anunciar la identidad virtual.

### La interfaz conserva un estilo anterior

Recarga la página. Si la aplicación estaba abierta durante un despliegue, ciérrala
y vuelve a abrirla para que el service worker active la versión nueva de los
recursos.

---

Para tareas de servidor, recuperación del administrador y copias de seguridad de
los datos de MeshPulse, consulta la sección [Operación](../README.md#operación)
del README.
