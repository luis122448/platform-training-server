![Logo del Projecto](./resources/logo.png)

# Platform Training - Media

Servicio de video autoalojado de **Platform Training**, una academia online: subida de videos,
transcodificación a HLS con ffmpeg y streaming con URLs firmadas y temporales. Escrito en Python
(FastAPI) y desplegado en Kubernetes junto al backend Spring Boot.

## Demo en Vivo

**https://platform-training.bbg.pe** · API: `https://platform-training.bbg.pe/media-api/docs`

Acceso demo: empresa `0000000001`, usuario `TEST`, contraseña `1073741824` (la tarjeta *Demo access* del login rellena el formulario y el código de verificación).

## Características
- Python 3.12, FastAPI y SQLAlchemy 2 (psycopg 3) sobre la misma base PostgreSQL del backend.
- Autenticación con los **mismos JWT** que emite Spring Boot (HS512, `JWT_SECRET`; si el secreto
  mide menos de 64 bytes se deriva con SHA-512, igual que `JWTUtils`). Subir y borrar requiere `ROLE_ADMIN`.
- Subida en streaming (multipart parseado por bloques directo al volumen, sin cargar el archivo en
  memoria), límite configurable (4 GB por defecto).
- Worker de transcodificación (misma imagen): HLS VOD con dos calidades, 480p (~1 Mbps) y 720p
  (~2.5 Mbps), audio AAC 128k, segmentos de 6 s, `master.m3u8`, miniatura y duración con ffprobe.
  Nunca escala hacia arriba; tolerante a reinicios.
- Entrega con nginx `secure_link`: URLs firmadas por directorio que caducan a las 6 h, tipos MIME
  HLS, rangos de bytes, cabeceras de caché y sin CORS (solo mismo origen).
- Imagen Docker `python:3.12-slim` + ffmpeg, usuario no root.

## Arquitectura

```
 Admin ──POST /media-api/videos──► media-api ──► /data/originals/<id>      (PVC NFS RWX 200Gi)
                                       │          tbl_media_video: UPLOADED
                                       ▼
                                  media-worker  (SELECT … FOR UPDATE SKIP LOCKED, ffmpeg)
                                       │          /data/media/<id>/master.m3u8, 480p/, 720p/, thumbnail.jpg
                                       ▼          tbl_media_video: READY
 Alumno ──GET /media-api/videos/<id>──► hlsUrl firmado
        ──GET /media/<md5>/<exp>/<id>/master.m3u8 ──► media-nginx (secure_link, solo lectura)
```

| Componente | Imagen / comando | Rol |
|------------|------------------|-----|
| `media-api` | `platform-training-server` · `uvicorn app.main:app` | Catálogo, subida, borrado, URLs firmadas |
| `media-worker` | `platform-training-server` · `python -m app.worker` | ffmpeg → HLS, miniatura, estado en la BD |
| `media-nginx` | `nginx:stable` | Sirve `/media/…` validando la firma |

### Ciclo de vida de un video

`UPLOADED` → `PROCESSING` → `READY` | `FAILED`. El worker toma una fila a la vez con
`FOR UPDATE SKIP LOCKED` y renueva `heartbeat_at` cada 30 s; una fila `PROCESSING` sin latido por más
de 5 min (pod eliminado, nodo caído) se vuelve a tomar, hasta 3 intentos. Ante `SIGTERM` el trabajo
vuelve a `UPLOADED`. La salida se escribe en `/data/media/.<id>.tmp` y se renombra al terminar, así
nginx nunca sirve una escalera a medias. El original se borra tras el éxito (`KEEP_ORIGINALS=false`):
el volumen NFS no se puede ampliar y las renditions son lo que se reproduce.

### URLs firmadas

El token va en la **ruta**, no en el query string:

```
/media/<md5>/<expires>/<id>/master.m3u8
md5 = base64url( md5("<expires>/media/<id>/ <MEDIA_SIGNING_SECRET>") )   # sin "="
```

Los reproductores HLS (hls.js, Safari, ffprobe) resuelven las variantes y segmentos de forma relativa
(`720p/index.m3u8`, `seg_0001.ts`), por lo que heredan el prefijo firmado sin reescribir playlists.
nginx valida con `secure_link $st,$exp; secure_link_md5 "$exp/media/$vid/ $secret"`; una firma
inválida, ausente o vencida responde **403**.

## Endpoints

Prefijo público `/media-api`: la aplicación sirve sus rutas bajo ese prefijo (`API_PREFIX`) y el
HTTPRoute las reenvía sin reescritura. Autenticación: `Authorization: Bearer <access token>` (el mismo
que guarda el frontend en la cookie `token-platform-training`).

| Método | Ruta | Acceso | Respuesta |
|--------|------|--------|-----------|
| GET | `/media-api/health` | público | `{"status":"UP"}` |
| GET | `/media-api/health/ready` | público | BD + volumen (readiness) |
| GET | `/media-api/videos` | usuario | Videos `READY`; admin con `?all=true` ve todos |
| GET | `/media-api/videos/{id}` | usuario | `{id,title,description,status,durationSeconds,width,height,renditions,thumbnailUrl,hlsUrl,credit,sourceUrl,createdAt}` |
| POST | `/media-api/videos` | admin | multipart `file`, `title`, `description`, `credit`, `sourceUrl` → `202 {id,status:"PROCESSING"}` |
| DELETE | `/media-api/videos/{id}` | admin | `204` (borra fila, HLS y original) |
| GET | `/media-api/docs` | público | Swagger UI |

```bash
curl -H "Authorization: Bearer $TOKEN" \
  -F file=@pelicula.mp4 -F title="Mi clase" -F credit="© Autor | CC BY 4.0" \
  https://platform-training.bbg.pe/media-api/videos
```

## Variables de Entorno

| Variable | Por defecto | Descripción |
|----------|-------------|-------------|
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DATABASE`, `POSTGRES_USERNAME`, `POSTGRES_PASSWORD` | `localhost`, `5432`, `platform_training`, `platform_training`, — | Misma BD que Spring Boot |
| `JWT_SECRET` | — | Secreto compartido con Spring Boot |
| `MEDIA_SIGNING_SECRET` | — | Secreto de las URLs firmadas (compartido con media-nginx) |
| `SIGNED_URL_TTL_SECONDS` | `21600` | Vigencia de `hlsUrl` / `thumbnailUrl` (6 h) |
| `API_PREFIX`, `MEDIA_PREFIX` | `/media-api`, `/media` | Prefijos públicos |
| `MAX_UPLOAD_BYTES` | `4294967296` | Tamaño máximo de subida (4 GiB) |
| `DATA_DIR` | `/data` | Volumen compartido (`originals/`, `media/`) |
| `KEEP_ORIGINALS` | `false` | Conservar el archivo subido tras transcodificar |
| `WORKER_POLL_SECONDS`, `WORKER_STALE_SECONDS`, `WORKER_MAX_ATTEMPTS` | `5`, `300`, `3` | Worker |
| `FFMPEG_PRESET`, `FFMPEG_THREADS` | `veryfast`, `0` (auto) | Codificación x264 |

## Repositorios Relacionados

### Repositorio Actual
- [platform-training-server](https://github.com/luis122448/platform-training-server)

### Repositorios Relacionados

- [platform-training-angular](https://github.com/luis122448/platform-training-angular) — Frontend: aplicación web (Angular 16 + Tailwind).
- [platform-training-springboot](https://github.com/luis122448/platform-training-springboot) — Backend: API REST (Spring Boot 3.1 + Java 17).
- [platform-training-react](https://github.com/luis122448/platform-training-react) — Reproductor HLS (React + hls.js) que consume este servicio.
- [platform-training-postgres](https://github.com/luis122448/platform-training-postgres) — Base de datos: PostgreSQL 17 (tabla `tbl_media_video` en `07-media.sql`).
- [platform-training-bash](https://github.com/luis122448/platform-training-bash) — Despliegue: manifiestos de Kubernetes, GitLab CI y scripts.

Los repositorios se publican en GitHub y en el grupo **Platform Training** de GitLab (`git.bbg.pe/platform-training`), donde corren los pipelines.

## Configuración del Entorno

1. **Clonar el Repositorio**
    ```bash
    git clone https://github.com/luis122448/platform-training-server.git
    cd platform-training-server
    ```

2. **Instalar dependencias** (requiere `ffmpeg` en el sistema)
    ```bash
    python3.12 -m venv .venv && source .venv/bin/activate
    pip install -r requirements-dev.txt
    python -m pytest -q tests
    ```

3. **Variables de entorno** (nada se escribe en archivos versionados)
    ```bash
    export POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_PASSWORD=change-me
    export JWT_SECRET='<el mismo de Spring Boot>' MEDIA_SIGNING_SECRET="$(openssl rand -hex 32)"
    export DATA_DIR="$PWD/data"
    ```
    La tabla se crea con `platform-training-postgres/src/scripts/docker/07-media.sql`.

4. **Ejecutar API, worker y nginx**
    ```bash
    uvicorn app.main:app --port 8000 &
    python -m app.worker &
    docker run --rm -p 8080:80 -e MEDIA_SIGNING_SECRET -e NGINX_ENVSUBST_FILTER=MEDIA_ \
      -v "$PWD/nginx/media.conf.template:/etc/nginx/templates/default.conf.template:ro" \
      -v "$DATA_DIR:/data:ro" nginx:stable
    ```
    API en `http://localhost:8000/media-api/docs`; los `hlsUrl` se sirven en `http://localhost:8080`.

## Despliegue en Producción

En cada push a `main`, GitLab CI ejecuta las pruebas, construye la imagen
`harbor.bbg.pe/platform-training/platform-training-server` (`1.1.<pipeline>` y `production`) y
actualiza los Deployments `media-api-deployment` y `media-worker-deployment` del namespace
`platform-training` (cluster local-ha).

Los manifiestos viven en `platform-training-bash/kubernetes/50-media.yml`:
PVC `media-storage` (200Gi, `nas-aimax`, RWX), `media-api` (Service `:8000`), `media-worker`
(2–6 CPU, preferencia por los nodos Ryzen 5825U) y `media-nginx` (2 réplicas, Service `:80`, volumen
de solo lectura, configuración en un ConfigMap). El HTTPRoute (`40-httproute.yml`) envía
`/media-api` y `/media` a estos servicios; el resto sigue yendo a Angular.

## Contenido Demo

Cortometrajes abiertos de la Blender Foundation (www.blender.org), con su crédito en el campo `credit`:
*Big Buck Bunny* (2008), *Sintel* (2010) y *Tears of Steel* (2012), licencia
[CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).

## Contribuciones
Las contribuciones son bienvenidas. Siéntete libre de mejorar este proyecto, agregar nuevas características o corregir problemas identificados. Para contribuir, crea un Pull Request o abre un Issue.

## Licencia
Este proyecto está bajo la licencia MIT License.
