# Otzo: arquitectura distribuida y sincronizada

Proyecto final integrador de Bases de Datos en la Nube (UPQROO). Otzo es el punto de venta de una cadena de tiendas: las operaciones se guardan en **tres clústeres de MongoDB Atlas** y un servicio ETL las copia cada 3 minutos a **PostgreSQL en Neon**, de donde salen las estadísticas.

```
 Clientes               API REST                    MongoDB Atlas              ETL            PostgreSQL
 (100 bots en la   ──►  Python + Flask      ──►  Cluster Mongo #1  (usuarios 1-33)   ─┐
  máquina virtual)      enrutador por            Cluster Mongo #2  (usuarios 34-66)  ─┼──►  cada 3 min  ──►  Neon
                        usuarios activos         Cluster Mongo #3  (usuarios 67-100) ─┘
                                                                                          └──►  Neon respaldo
                                                                                                (copia espejo)
```

La comparación punto por punto contra el documento del proyecto está en [CUMPLIMIENTO_PROYECTO.md](CUMPLIMIENTO_PROYECTO.md). Los bots, el dashboard y la máquina virtual están en la carpeta `otzo-bots`.

## Capas

| Capa del documento | Dónde está |
| --- | --- |
| 1. Clientes (bots) | Carpeta `otzo-bots` (corren en la máquina virtual) |
| 2. API REST | `iniciar_api.py`, `aplicacion/servidor_api.py`, `aplicacion/rutas_*.py` |
| 3. Servidor de aplicación: transacciones y concurrencia | `aplicacion/rutas_ventas.py`, `aplicacion/rutas_productos.py` |
| 3. Programador (cada 3 minutos) | `aplicacion/programador_etl.py` |
| 3. Escalamiento dinámico por usuarios activos | `aplicacion/enrutador_clusteres.py` |
| 4. Servicio ETL | `aplicacion/sincronizacion_etl.py` |
| MongoDB (3 clústeres) | `aplicacion/conexion_mongo.py` |
| PostgreSQL (principal y respaldo, con cambio automático) | `aplicacion/conexion_neon.py` |

Todos los archivos de la API (carpeta `aplicacion/`):

| Archivo | Qué hace |
| --- | --- |
| `configuracion.py` | Lee `.env` y guarda los valores fijos (capacidad 33/33/34, zona horaria, traslape del ETL) |
| `datos_fijos.py` | Sucursales, cajas y catálogo base de productos |
| `conexion_mongo.py` | Conecta los 3 clústeres de Atlas y carga los datos base en uno vacío |
| `conexion_neon.py` | Las dos bases de Neon: consultas en la activa, cambio al respaldo y regreso a la principal |
| `enrutador_clusteres.py` | Usuarios activos y el clúster de cada uno |
| `peticion_actual.py` | Quién hace la petición y qué clúster la atiende |
| `rutas_productos.py` | Alta, cambio con versión, ajuste de stock atómico y baja lógica |
| `rutas_ventas.py` | Registro de ventas con descuento atómico de stock |
| `rutas_monitoreo.py` | `/health`, `/clusters`, `/usuarios`, `/metrics` y las consultas del dashboard |
| `consultas_dashboard.py` | Pendientes, historial por hora, ejemplo de transformación y movimientos |
| `estadisticas.py` | Ventas por sucursal, productos más vendidos y ventas por clúster (en PostgreSQL) |
| `sincronizacion_etl.py` | El ETL: extraer, transformar y cargar en las dos bases |
| `programador_etl.py` | Corre el ETL cada 3 minutos |
| `textos_legibles.py` | Los textos en palabras que se guardan junto a cada documento |
| `validaciones.py` | Revisión estricta de lo que llega a la API |
| `servidor_api.py` | Arma la aplicación Flask con todas las rutas |

## API REST

Catálogos (CRUD). Mandan el encabezado `X-Cliente` para identificarse y la API responde con `X-Cluster`, el clúster que les tocó.

| Método | Ruta | Qué hace |
| --- | --- | --- |
| GET | `/api/productos` | Lista el inventario |
| POST | `/api/productos` | Alta de producto |
| PUT | `/api/productos/<id>` | Cambio de código, nombre y precio (pide la `version` que se tenía; el stock no se toca aquí) |
| PATCH | `/api/productos/<id>/stock` | Suma o resta piezas sin versión: `{ "cantidad": 40 }` o `{ "cantidad": -3 }` |
| DELETE | `/api/productos/<id>?version=n` | Baja lógica |
| GET | `/api/ventas` | Últimas ventas |
| POST | `/api/ventas` | Registra una venta y descuenta stock |
| GET | `/api/sucursales` | Catálogo de sucursales |

Consultas y monitoreo (también responden bajo `/api/…`):

| Ruta | Qué devuelve |
| --- | --- |
| GET `/estadisticas?dias=0` | Ventas por sucursal, productos más vendidos y ventas por clúster (PostgreSQL) |
| GET `/sincronizacion` | Estado (`sincronizado`, `en_ejecucion`, `error`), última y próxima corrida, pendientes e historial |
| GET `/sincronizacion/pendientes` | Cada movimiento que falta por copiar, con el cliente (bot) que lo hizo y el clúster donde se guardó |
| GET `/sincronizacion/historial?horas=24` | Las corridas del ETL agrupadas por hora, con su origen (automática o manual) y lo copiado de cada clúster |
| GET `/transformacion/ejemplo?n=0` | Una venta real: su documento JSON en MongoDB y las filas que generó en `clientes`, `ventas` y `venta_detalle` |
| GET `/health` | Salud de la API, de PostgreSQL y de cada clúster de MongoDB |
| GET `/clusters` | Estado de cada clúster, usuarios que atiende, peticiones y documentos |
| GET `/usuarios` | Usuarios activos y el clúster de cada uno |
| GET `/metrics` | Documentos totales y sincronizados, clústeres activos, usuarios conectados, registros, tablas, errores de carga y última sincronización |

Sincronización manual: `POST /api/sync`.

## Escalamiento dinámico

| Usuarios activos | Clúster utilizado |
| --- | --- |
| 1 - 33 | Cluster Mongo #1 |
| 34 - 66 | Cluster Mongo #2 |
| 67 - 100 | Cluster Mongo #3 |

- La capacidad de cada clúster (33, 33 y 34) está fija en `aplicacion/configuracion.py` (`CAPACIDAD_POR_CLUSTER`).

- Un cliente cuenta como usuario activo mientras hace peticiones (15 segundos sin actividad lo dan de baja) o hasta que avisa con `POST /api/sesion/salir`. Con `POST /api/sesion/presente` avisa que sigue activo sin pedir datos y recibe su clúster: así los bots conservan su lugar mientras esperan turno en la cola de su clúster.
- Al primer contacto recibe el primer clúster con lugar libre y todas sus operaciones van ahí.
- Cuando se desocupa un clúster anterior, los clientes se recorren al empezar su siguiente tarea, de modo que siempre se llenan primero los primeros.
- Cada clúster tiene sus propias colecciones (`ventas`, `productos`, `operaciones`, `sucursales`) y arranca con el mismo catálogo base. Las existencias son por clúster.
- Si un clúster no está disponible, sus usuarios se reparten entre los demás.

## Concurrencia

- **Código, nombre y precio** llevan un número de `version`. `PUT` y `DELETE` piden la versión que el cliente tenía; si otro cliente ya cambió el producto, la API responde 409 con los datos actuales y no pisa nada. Los bots reintentan hasta 3 veces, esperando un tiempo al azar entre intentos.
- **El stock no usa versión.** Las ventas lo restan y `PATCH /api/productos/:id/stock` lo suma, siempre en una sola operación atómica de MongoDB. Así 30 bots pueden vender y resurtir el mismo producto a la vez sin perder ningún cambio y sin conflictos. Una venta solo se cobra si alcanza la existencia.

## Sincronización (ETL)

Corre sola cada 3 minutos (`ETL_CRON=*/3 * * * *`) y también con el botón «Sincronizar ahora». Por cada clúster:

1. **Extraer:** solo lo que cambió desde su última sincronización, más un traslape de 120 segundos.
2. **Transformar:** un documento de venta se separa en 1 fila de `ventas`, N de `venta_detalle` y, si trae teléfono, 1 de `clientes`.
3. **Cargar:** en una transacción por clúster. Si falla, se deshace y se reintenta en la siguiente corrida.

Integridad:

- **Sin duplicados:** la llave primaria es el `_id` de MongoDB y la carga ignora lo que ya existe.
- **Productos al día:** un producto se actualiza en PostgreSQL si trae una versión más nueva, o la misma versión con un cambio más reciente (los cambios de stock no suben la versión).
- **Sin pérdidas:** una venta toma su fecha antes de terminar de guardarse; el traslape hace que la siguiente corrida vuelva a mirar ese lapso.
- **Trazabilidad:** cada fila guarda de qué clúster vino (`cluster_id`), las operaciones guardan quién las hizo y cada corrida queda en `historial_sincronizacion`.

## Base de respaldo (PostgreSQL)

Hay dos bases de Neon, en proyectos distintos:

| Base | Variable | Usuario con el que entra la API | Para qué |
| --- | --- | --- | --- |
| Principal | `NEON_URL_PRINCIPAL` | dueño (`neondb_owner`) | Atiende todas las consultas |
| Respaldo | `NEON_URL_RESPALDO` | `postgres_user` (solo CRUD) | Copia espejo; atiende solo si la principal cae |

- **Copia espejo:** en cada corrida, el ETL carga lo mismo en las dos bases. Cada una lleva su propia marca de agua por clúster, así que si una estuvo caída, la siguiente corrida le copia todo lo que le falta desde MongoDB.
- **Si la principal cae**, la siguiente consulta ya la responde el respaldo y la API sigue trabajando. Cada 15 segundos revisa la principal; cuando vuelve, regresa a ella sola.
- **Dónde se ve:** `/health` queda en `degradado` y dice qué base está activa; `/metrics` también. En el dashboard aparece «BASE DE RESPALDO» en rojo junto a PostgreSQL, y la bitácora de los bots avisa cada cambio.
- **La tabla `historial_sincronizacion` es propia de cada base:** registra las corridas que esa base recibió. Las demás tablas quedan idénticas.

Roles de la base de respaldo:

| Rol | Puede |
| --- | --- |
| `postgres_user` | CRUD en todas las tablas, vistas y funciones. No puede crear, modificar ni borrar tablas. |
| `postgres_developer` | CRUD, y además crear tablas y modificar o borrar cualquiera (es dueño de todas). |

Las tablas, llaves, índices, vistas y funciones ya existen en las dos bases. La API no crea ni modifica tablas: al arrancar solo revisa que las 9 tablas existan y registra los 3 clústeres en la tabla `clusters`. Si el esquema cambia, hay que aplicarlo en las dos bases con un rol que pueda (el dueño o `postgres_developer`).

## Modelo de datos

MongoDB (en cada clúster): `ventas`, `productos`, `operaciones`, `sucursales`.

PostgreSQL: 9 tablas (`clusters`, `sucursales`, `clientes`, `productos`, `ventas`, `venta_detalle`, `operaciones`, `estado_sincronizacion`, `historial_sincronizacion`), 9 llaves foráneas, 19 índices, 2 vistas (`vista_ventas_por_sucursal`, `vista_ventas_por_cluster`) y 2 funciones (`ventas_por_sucursal`, `productos_mas_vendidos`).

## Usuarios y roles

| Base | Rol | Permisos | Usuario |
| --- | --- | --- | --- |
| MongoDB | `mongo_developer` | readWrite, dbAdmin | `developer1` |
| MongoDB | `mongo_user` | readWrite | `user1` |
| PostgreSQL | `postgres_developer` | Login, Connect, Create, Usage, CRUD, Alter Default Privileges | `dev1` |
| PostgreSQL | `postgres_user` | Login, CRUD, uso de vistas y funciones | `usr1` |

Los roles de MongoDB existen en los tres proyectos de Atlas. Atlas no ofrece `userAdmin` para roles propios: ahí los usuarios se administran desde su consola.

## Cómo ejecutarlo

Necesitas Python 3.12 o más reciente. La primera vez, crea el entorno e instala las dependencias (en PowerShell):

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requisitos.txt
```

Para arrancar la API:

```
.venv\Scripts\python.exe iniciar_api.py
```

Lo normal es arrancarla con `Iniciar bots.cmd` (carpeta `otzo-vm`), que la abre en su propia ventana.

La API queda en http://localhost:3000 (escucha en IPv4 e IPv6). No tiene páginas web: la raíz responde con la lista de rutas, y los clientes son los bots. Las tablas de PostgreSQL y los índices de MongoDB ya existen; al arrancar, la API solo revisa que estén y, si un clúster está vacío, le carga las sucursales y el catálogo base.

Configuración en `.env` (ver `.env.example`). Son las únicas variables que lee la API:

- `PUERTO_API`: puerto de la API (3000).
- `MONGODB_BASE`: nombre de la base en los tres clústeres (`sistema`).
- `MONGODB_USUARIO` y `MONGODB_CONTRASENA`: el usuario `user1` y su contraseña, la misma en los tres proyectos de Atlas.
- `MONGODB_HOST_1`, `MONGODB_HOST_2`, `MONGODB_HOST_3`: dirección de cada clúster.
- `NEON_URL_PRINCIPAL`: conexión a la base principal de Neon.
- `NEON_URL_RESPALDO`: conexión a la base de respaldo, con `postgres_user`. Si se deja vacía, la API trabaja solo con la principal.
- `ETL_CRON`: cada cuánto corre el ETL (`*/3 * * * *`; `off` lo desactiva).

Los clústeres 2 y 3 solo aceptan conexiones desde las IP de su lista (Atlas → Network Access). Si tu IP cambia, agrégala ahí.

## Límites conocidos

- La API usa HTTP sin cifrar y no tiene inicio de sesión: está pensada para la red local.
- Las existencias son por clúster; no se igualan entre clústeres.
