# Despliegue versionado en Debian

## Actualizar GitHub desde Windows

Esta distribución contiene código fuente, pruebas y plantillas, no credenciales. Extrae el ZIP **sobre tu clon local existente** de `payroll-distributor` (conserva `.git`, `.env`, `config/employees.json` y `certs/`). No reemplaces la carpeta completa con una vacía. Confirma que las credenciales siguen ignoradas por Git y revisa el diff antes de publicar:

```powershell
cd "$HOME\Documents\Dev\payroll-distributor"
git status
git diff
git check-ignore .env config/employees.json
# Revisa la lista antes de hacer commit.
git add -A
git diff --cached --stat
git commit -m "feat: gestor documental y control de firmas RH"
git push origin main
```

Alternativamente, aplica el parche de la entrega sobre la revisión original con `git apply --check ruta-del-parche` y `git apply ruta-del-parche` en vez de extraer el ZIP. Si tu rama ya cambió, resuelve los conflictos localmente. No subas el ZIP original ni respaldos de nómina. La configuración sensible sigue siendo local.

## Primera actualización en Debian

Requisitos: Git, `flock` (util-linux), Python 3 del host para consultar el nombre Compose sin imprimir secretos, Docker Engine y Docker Compose v2 con `up --wait` y `config --format json`. Debes tener acceso autenticado al repositorio GitHub (preferiblemente una deploy key SSH de solo lectura; no incrustes tokens en la URL de Git). El script utiliza `origin` y, por defecto, `main`.

Si `~/payroll-distributor` **ya es un clon limpio** y está en `main`:

```bash
cd ~/payroll-distributor
git status
git pull --ff-only origin main
bash deploy.sh
```

Antes de la primera descarga, conserva cualquier modificación local necesaria en `.env`. Si `git status` muestra cambios en archivos versionados, revisa y concilia manualmente; no uses `git reset --hard`. El script no modifica esos cambios.

Si la carpeta de Debian proviene de un ZIP y **no es un clon Git**, puedes conservarla y clonar en un directorio hermano. No es necesario mover ni borrar el volumen:

```bash
cd ~
git clone https://github.com/joaquinEdulag/payroll-distributor.git payroll-distributor-git
cd ~/payroll-distributor-git
cp -a ~/payroll-distributor/.env .env
cp -a ~/payroll-distributor/config/employees.json config/
cp -a ~/payroll-distributor/certs/. certs/
chmod 600 .env
# Revisa permisos para UID/GID 10001 de los archivos montados.
docker compose config --quiet
bash deploy.sh
```

Si usas una deploy key SSH, reemplaza la URL de `git clone` por la URL SSH configurada y verifica `git remote -v` antes de desplegar. Si falta algún archivo privado porque usas variables JSON o secreto en vez de certificado, ajusta solo el paso de copia correspondiente. No copies `config/patterns.json` sobre la versión nueva salvo que hayas validado y versionado tus reglas locales. Este procedimiento mantiene el directorio anterior como respaldo. El nombre Compose se fija en `payroll-distributor` para reutilizar el servicio `payroll` y el volumen `payroll-distributor_payroll_data` incluso desde la carpeta hermana. Confirma que este sea el nombre del proyecto existente con `docker compose ls` y `docker volume ls`; si tu instalación usa otro nombre, conserva su `COMPOSE_PROJECT_NAME` y usa `ALLOW_CUSTOM_COMPOSE_PROJECT=1` **solo tras comprobar el volumen correcto**.

## Actualizaciones siguientes: un comando

Desde el clon en Debian:

```bash
bash deploy.sh
# Opcional: bash deploy.sh dev (requiere estar ya en la rama dev)
```

El script:

1. Bloquea despliegues concurrentes y exige un clon limpio, en la rama esperada.
2. Descarga `origin/<rama>` y avanza exclusivamente por fast-forward; no borra ni fuerza cambios ni acepta commits locales no publicados.
3. Valida Compose y construye la imagen con el hash Git de la revisión, antes de recrear el servicio.
4. Comprueba que no haya trabajos pendientes en el contenedor activo. Respalda SQLite mediante su API de backup a `.deploy-backups/` (permisos privados), sin copiar WAL en caliente ni exportar recibos. Ejecuta `quick_check`. No incluye los ZIP temporales ni sesiones de autenticación; administra y protege los respaldos conforme a las reglas de RH.
5. Recrea únicamente `payroll`, conserva el volumen y espera el healthcheck. Si no queda saludable, informa el fallo; no borra datos ni restaura automáticamente versiones antiguas.

No se reinician los demás servicios de Debian. La cola sigue usando su mecanismo de recuperación frente a reinicios; coordina una ventana de mantenimiento para que nadie inicie una importación entre la comprobación y la recreación. Si hay un volumen preexistente y el contenedor está detenido, el script se niega a recrearlo sin respaldo: arranca la versión anterior para respaldar o realiza un respaldo offline del volumen y, solo después, usa `ALLOW_OFFLINE_VOLUME=1 bash deploy.sh`. No uses `docker compose down -v`.

Para revisar:

```bash
docker compose ps
docker compose logs --tail=100 payroll
git log -1 --oneline
```

Los backups contienen datos personales y deben mantenerse fuera de Git, con permisos restringidos y cifrado conforme a las políticas de la empresa. No sustituyen un respaldo integral del volumen, la configuración privada y SharePoint. No hagas rollback de una imagen sin comprobar compatibilidad de esquema y respaldo.

## Acceso desde la red

La configuración existente de `.env` sigue prevaleciendo. Para pruebas internas controladas en tu Debian:

```dotenv
AUTH_MODE=key
APP_BIND=10.9.25.19
APP_PORT=8090
DRY_RUN=true
```

Acceso: `http://10.9.25.19:8090` si ese puerto está libre y la red lo permite. El modo por clave no identifica personas y HTTP no protege datos en tránsito. Úsalo solamente en un entorno de pruebas, preferiblemente con túnel SSH y datos ficticios. Para producción usa HTTPS y Entra (ver `GESTOR_RH.md`).

## Proxy HTTPS existente (opcional, no se instala automáticamente)

Se incluye `compose.proxy.yaml` y `deploy/nginx-payroll.conf.example`. Elige un nombre DNS interno que resuelva a `10.9.25.19` y un certificado válido para los equipos de RH. No ocupes los puertos 80/443 directamente con payroll: ya existe `nginx_proxy`.

1. Inspecciona las redes y configuración persistente de `nginx_proxy`. Conecta ambos servicios a una red Docker externa dedicada; una forma inicial es `docker network create payroll_proxy` y `docker network connect payroll_proxy nginx_proxy` (si aún no existe la red/conexión). Persiste esa red en la configuración del proxy para que se conserve al recrearlo.
2. En `.env`, establece `COMPOSE_FILE=compose.yaml:compose.proxy.yaml`, `APP_BIND=127.0.0.1`, `APP_PORT=8090` y `APP_PUBLIC_URL=https://<nombre-interno>`. No alteres el resto de la configuración privada. Agrega el virtual host adaptado de `deploy/nginx-payroll.conf.example` al directorio que el proxy monta; usa las rutas reales de sus certificados. El alias interno será `payroll-distributor:8080`. Ajusta `client_max_body_size` si aumentas `MAX_ZIP_SIZE_MB`.
3. Configura Entra UI y roles como indica `GESTOR_RH.md`. Despliega payroll primero, prueba que el proxy resuelva el alias, valida `docker exec nginx_proxy nginx -t` y recarga con `docker exec nginx_proxy nginx -s reload` únicamente si la validación fue exitosa. Verifica que los otros virtual hosts sigan funcionando. El ejemplo usa el DNS de Docker con resolución dinámica para que el proxy no requiera recarga en cada recreación del backend; comprueba esa resolución en tu instalación.
4. Verifica acceso desde una Surface con certificado confiable, permisos SharePoint individuales, inicio de sesión y desconexión. Restringe el virtual host a la red de la organización. No publiques el puerto HTTP en Internet. No registres la query de `/auth/callback` en logs del proxy.

## Desarrollo en Windows

Puedes editar con VS Code y ejecutar Docker Desktop (contenedores Linux). Mantén una configuración separada de la productiva, con `DRY_RUN=true`, sitio de pruebas y datos ficticios. Para ejecutar pruebas unitarias sin Graph real:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

También puedes ejecutarlas dentro de WSL. La ruta de datos y los archivos configurados para Docker (`/data`, `/app/config/...`) no son rutas nativas de Windows; para ejecución nativa cambia esas rutas en las variables de entorno. Las pruebas crean un catálogo ficticio temporal. No necesitan ni leen tu `.env`. El workflow GitHub Actions ejecuta las pruebas en Linux al publicar cambios; no despliega automáticamente a Debian.
