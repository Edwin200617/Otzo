# Otzo: arquitectura distribuida y sincronizada

Proyecto final integrador de Bases de Datos en la Nube (UPQROO). Otzo es el punto de venta de una cadena de tiendas: las operaciones se guardan en **tres clústeres de MongoDB Atlas** y un servicio ETL las copia cada 3 minutos a **PostgreSQL en Neon**, de donde salen las estadísticas.

```
 Clientes               API REST                    MongoDB Atlas              ETL            PostgreSQL
 (9 bots en la     ──►  Node.js + Express   ──►  Cluster Mongo #1  (usuarios 1-3)  ─┐
  máquina virtual)      enrutador por            Cluster Mongo #2  (usuarios 4-6)  ─┼──►  cada 3 min  ──►  Neon
                        usuarios activos         Cluster Mongo #3  (usuarios 7-9)  ─┘
```

La comparación punto por punto contra el documento del proyecto está en [CUMPLIMIENTO_PROYECTO.md](CUMPLIMIENTO_PROYECTO.md). Los bots, el dashboard y la máquina virtual están en la carpeta `otzo-bots`.

## Capas

| Capa del documento | Dónde está |
| --- | --- |
| 1. Clientes (bots) | Carpeta `otzo-bots` (corren en la máquina virtual) |
| 2. API REST | `src/server.js`, `src/routes/` |
| 3. Servidor de aplicación: transacciones y concurrencia | `src/routes/ventas.js`, `src/routes/productos.js` |
| 3. Scheduler (cada 3 minutos) | `src/sync/scheduler.js` |
| 3. Escalamiento dinámico por usuarios activos | `src/enrutador.js` |
| 4. Servicio ETL | `src/sync/syncService.js` |
| MongoDB (3 clústeres) | `src/db/mongo.js` |
| PostgreSQL (tablas, llaves, índices, vistas, funciones) | `src/db/postgres.js` |
| Roles y usuarios de PostgreSQL | `sql/roles_postgres.sql` |

## API REST

Catálogos (CRUD). Mandan el encabezado `X-Cliente` para identificarse y la API responde con `X-Cluster`, el clúster que les tocó.

| Método | Ruta | Qué hace |
| --- | --- | --- |
| GET | `/api/productos` | Lista el inventario |
| POST | `/api/productos` | Alta de producto |
| PUT | `/api/productos/:id` | Cambio (pide la `version` que se tenía) |
| DELETE | `/api/productos/:id?version=n` | Baja lógica |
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
| 1 - 3 | Cluster Mongo #1 |
| 4 - 6 | Cluster Mongo #2 |
| 7 - 9 | Cluster Mongo #3 |

- Un cliente cuenta como usuario activo mientras hace peticiones (15 segundos sin actividad lo dan de baja) o hasta que avisa con `POST /api/sesion/salir`.
- Al primer contacto recibe el primer clúster con lugar libre y todas sus operaciones van ahí.
- Cuando se desocupa un clúster anterior, los clientes se recorren al empezar su siguiente tarea, de modo que siempre se llenan primero los primeros.
- Cada clúster tiene sus propias colecciones (`ventas`, `productos`, `operaciones`, `sucursales`) y arranca con el mismo catálogo base. Las existencias son por clúster.
- Si un clúster no está disponible, sus usuarios se reparten entre los demás.

## Sincronización (ETL)

Corre sola cada 3 minutos (`SYNC_CRON=*/3 * * * *`) y también con el botón «Sincronizar ahora». Por cada clúster:

1. **Extraer:** solo lo que cambió desde su última sincronización, más un traslape de 120 segundos.
2. **Transformar:** un documento de venta se separa en 1 fila de `ventas`, N de `venta_detalle` y, si trae teléfono, 1 de `clientes`.
3. **Cargar:** en una transacción por clúster. Si falla, se deshace y se reintenta en la siguiente corrida.

Integridad:

- **Sin duplicados:** la llave primaria es el `_id` de MongoDB y la carga ignora lo que ya existe.
- **Sin pérdidas:** una venta toma su fecha antes de terminar de guardarse; el traslape hace que la siguiente corrida vuelva a mirar ese lapso.
- **Trazabilidad:** cada fila guarda de qué clúster vino (`cluster_id`), las operaciones guardan quién las hizo y cada corrida queda en `historial_sincronizacion`.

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

Necesitas Node.js 18 o más reciente. En PowerShell usa `npm.cmd` en lugar de `npm`.

```bash
npm install
```

```bash
npm start
```

La API queda en http://localhost:3000. No tiene páginas web: la raíz responde con la lista de rutas, y los clientes son los bots. Las tablas, vistas y funciones de PostgreSQL se crean solas al arrancar.

Configuración en `.env` (ver `.env.example`):

- `DATABASE_URL`: conexión a Neon.
- `MONGODB_CONTRASENA`: la contraseña de `user1`, la misma en los tres proyectos de Atlas. Con ella la API usa los tres clústeres. Mientras esté vacía solo trabaja el clúster 1, con `MONGODB_URI`.
- `MONGODB_HOST_1`, `MONGODB_HOST_2`, `MONGODB_HOST_3`: dirección de cada clúster.

Los clústeres 2 y 3 solo aceptan conexiones desde las IP de su lista (Atlas → Network Access). Si tu IP cambia, agrégala ahí.

## Límites conocidos

- La API usa HTTP sin cifrar y no tiene inicio de sesión: está pensada para la red local.
- Las existencias son por clúster; no se igualan entre clústeres.
