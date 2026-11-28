# Otzo contra el documento del Proyecto Final Integrador

Cuarta revisión, 15 de noviembre de 2026. Compara cada requisito de *Proyecto_Final_Institucional_BDN.pdf* (UPQROO, Bases de Datos en la Nube) con lo que el sistema hace hoy. Los datos se tomaron de las bases reales.

**Resultado:** de los 62 puntos revisados, 61 se cumplen y 1 se cumple a medias. En la primera revisión eran 29, 10 y 23 sin cumplir; en la segunda, 58 y 4; en la tercera, 60 y 2.

> **Cambio del 27 de noviembre de 2026: 100 bots y clústeres de 33, 33 y 34.** Ahora hay 100 bots y cada clúster atiende más usuarios: 1 a 33 → Cluster Mongo #1, 34 a 66 → #2 y 67 a 100 → #3 (`CAPACIDAD_POR_CLUSTER` en `aplicacion/configuracion.py`). El documento del proyecto pide 1-3, 4-6 y 7-9; con `CAPACIDAD_POR_CLUSTER = [3, 3, 3]` en la API y `CANTIDAD_DE_BOTS = 9` en los bots, el sistema vuelve exactamente a ese reparto. El stock ya no usa versión: se suma o resta de forma atómica, así que vender y resurtir no generan conflictos; código, nombre y precio siguen protegidos por versión (409 y hasta 3 reintentos). Prueba con los tres clústeres reales: 100 usuarios activos repartidos 33/33/34, 1,299 ciclos en 90 segundos, 0 errores, y después de sincronizar, 527 de 527 productos con el mismo stock y precio en MongoDB y en PostgreSQL. Las tablas de abajo son de la revisión del 15 de noviembre, hecha con 9 bots.

**Los tres clústeres ya trabajan.** La API entra a los tres con `user1` (rol `mongo_user`) y al arrancar dice `Clusters de MongoDB conectados: 3 de 3`. El único punto a medias es `userAdmin`, que Atlas no ofrece en roles propios.

## 1. Objetivo general

| Requisito | Estado | Evidencia |
|---|---|---|
| Base NoSQL en MongoDB Atlas | Cumple | 3 clústeres: Cluster0, Cluster2 y Cluster3 |
| Base relacional PostgreSQL en Neon | Cumple | Base `neondb`, 9 tablas |
| Sincronización automática | Cumple | ETL cada 3 minutos; corridas a las 15:21, 15:24 y 15:27 sobre los tres clústeres |
| Integridad de los datos | Cumple | Ver sección 6 |
| Control de accesos con roles y usuarios | Cumple | Nombres exactos del documento en ambas bases |
| Servicios expuestos por API REST | Cumple | Catálogos, consultas y monitoreo |

## 2. Capa 1: clientes (bots)

| Requisito | Estado | Evidencia |
|---|---|---|
| Bots que simulan usuarios concurrentes | Cumple | 9 bots a la vez, con conflictos de versión reales |
| INSERT | Cumple | 300 en el contador del panel |
| UPDATE | Cumple | 197 |
| DELETE | Cumple | 62 (borrado lógico) |
| READ | Cumple | 570 |
| Cada cliente consume la API REST | Cumple | Los bots solo hablan HTTP, desde la máquina virtual |
| 1 a 3 usuarios → Cluster Mongo #1 | Cumple | Con 3 bots: `C1[bot-1, bot-2, bot-3]` |
| 4 a 6 usuarios → Cluster Mongo #2 | Cumple | Con 6 bots: `C2[bot-4, bot-5, bot-6]`, en el clúster real `cluster2.txvfhwv` |
| 7 a 9 usuarios → Cluster Mongo #3 | Cumple | Con 9 bots: `C3[bot-7, bot-8, bot-9]`, en el clúster real `cluster3.narscuc` |
| Detección automática de clientes activos y redirección | Cumple | `aplicacion/enrutador_clusteres.py`; la API responde `X-Cluster` |
| Que sean clústeres de MongoDB | Cumple | Tres clústeres de Atlas, uno por proyecto |

El reparto se probó con los tres clústeres reales de Atlas, encendiendo los bots de tres en tres (14 de noviembre, 15:22):

| Bots encendidos | Clúster #1 | Clúster #2 | Clúster #3 |
|---|---|---|---|
| 3 | bot-1, bot-2, bot-3 | en espera | en espera |
| 6 | bot-1, bot-2, bot-3 | bot-4, bot-5, bot-6 | en espera |
| 9 | bot-1, bot-2, bot-3 | bot-4, bot-5, bot-6 | bot-7, bot-8, bot-9 |
| Se apagan los bots 1 a 3 | bot-5, bot-6, bot-9 | bot-4, bot-7, bot-8 | en espera |
| Vuelven los bots 1 a 3 | bot-5, bot-6, bot-9 | bot-4, bot-7, bot-8 | bot-1, bot-2, bot-3 |

Al apagarse tres bots, los seis que quedan se acomodan en los clústeres 1 y 2, y el 3 queda en espera. Los que vuelven ocupan los lugares libres.

Un punto para confirmar con el profesor: la tabla del documento también se puede leer como «con 4 a 6 usuarios, todo pasa al Clúster 2». El sistema hace lo otro: los primeros 3 se quedan en el #1 y los siguientes van al #2.

## 3. Capa 2: API REST

| Requisito | Estado | Evidencia |
|---|---|---|
| Catálogos: GET, POST, PUT, DELETE | Cumple | `/api/productos` |
| GET /estadisticas | Cumple | Ventas por sucursal, productos más vendidos, ventas por clúster |
| GET /sincronizacion | Cumple | Estado, última y próxima corrida, pendientes, historial |
| GET /health | Cumple | API, PostgreSQL y cada clúster, con latencia |
| GET /clusters | Cumple | Estado, usuarios, peticiones y documentos por clúster |
| GET /usuarios | Cumple | Usuarios activos y el clúster de cada uno |
| GET /metrics | Cumple | Las ocho métricas del dashboard |
| Tecnología sugerida | Cumple | Python + Flask (API y ETL); los bots, en Python sin dependencias |

El diagrama rotula la conexión como «HTTPS». La API usa HTTP sin cifrar, porque todo corre en la misma PC.

## 4. Capa 3: servidor de aplicación

| Requisito | Estado | Evidencia |
|---|---|---|
| Registrar todas las operaciones en MongoDB | Cumple | `ventas` y `operaciones`, con el cliente que las hizo |
| Administración de concurrencia | Cumple | Versión por producto (409), stock atómico, índice único |
| Scheduler cada 3 minutos | Cumple | `ETL_CRON=*/3 * * * *` |

## 5. Capa 4: servicio ETL

| Requisito | Estado | Evidencia |
|---|---|---|
| Extraer registros modificados | Cumple | Marca de agua por clúster, más 120 segundos de traslape |
| Transformar documentos a tablas | Cumple | Venta → `ventas` + `venta_detalle` + `clientes`. El dashboard lo muestra animado con una venta real |
| Estructura del ejemplo (clientes, pedidos, detalle) | Cumple | `clientes`, `ventas` y `venta_detalle`, unidas por llaves foráneas |
| Cargar en PostgreSQL | Cumple | Una transacción por clúster, por lotes de 500 |

## 6. Integridad de datos

| Requisito | Estado | Evidencia |
|---|---|---|
| Evitar duplicados | Cumple | Llaves primarias y `ON CONFLICT`; 0 duplicados |
| Trazabilidad | Cumple | `cluster_id` en cada fila, `operaciones.cliente`, `historial_sincronizacion` |
| Consistencia | Cumple | Conciliación limpia; el riesgo de la primera revisión quedó corregido |

**Conciliación registro por registro**, clúster por clúster, después de tres sincronizaciones automáticas con los 9 bots escribiendo a la vez en los tres clústeres:

| Clúster | Ventas (MongoDB / PostgreSQL) | Operaciones | Productos | Perdidos | Sobrantes |
|---|---|---|---|---|---|
| Cluster Mongo #1 | 424 / 424 | 669 / 669 | 151 / 151 | 0 | 0 |
| Cluster Mongo #2 | 56 / 56 | 84 / 84 | 37 / 37 | 0 | 0 |
| Cluster Mongo #3 | 34 / 34 | 77 / 77 | 35 / 35 | 0 | 0 |
| **Total** | **514 / 514** | **830 / 830** | **223 / 223** | **0** | **0** |

Además: 1,251 renglones de venta en ambos lados, 0 productos atrasados de versión, 0 renglones sin venta o sin producto, 0 ventas cuyo total no cuadre con su detalle, 0 ventas ligadas a un producto de otro clúster y 0 errores en 35 corridas.

**El riesgo corregido.** Una venta toma su fecha antes de terminar de guardarse. Antes, una sincronización que arrancara en ese hueco la dejaba fuera para siempre. Ahora cada corrida relee los últimos 120 segundos; como la carga ignora lo repetido, no duplica. Además los productos se leen al final y, si una venta referencia un producto que no vino en el lote, se trae aparte, para que las llaves foráneas nunca fallen.

## 7. Usuarios y roles

### MongoDB (en los tres proyectos de Atlas)

| Pedido | Estado | Evidencia |
|---|---|---|
| Rol `mongo_developer` (readWrite, dbAdmin, userAdmin) | A medias | Tiene readWrite y dbAdmin. Atlas no ofrece userAdmin en roles propios |
| Rol `mongo_user` (readWrite) | Cumple | readWrite sobre `sistema` |
| Usuario `developer1` | Cumple | Con el rol `mongo_developer` |
| Usuario `user1` | Cumple | Con el rol `mongo_user` |

### PostgreSQL (Neon)

| Pedido | Estado | Evidencia |
|---|---|---|
| Rol `postgres_developer` | Cumple | Login, Connect, Create, Usage, CRUD, Alter Default Privileges |
| Rol `postgres_user` | Cumple | Login, CRUD, SELECT en vistas y EXECUTE en funciones; sin poder crear tablas |
| Usuario `dev1` | Cumple | Miembro de `postgres_developer` |
| Usuario `usr1` | Cumple | Miembro de `postgres_user` |
| Vistas y funciones | Cumple | 2 vistas y 2 funciones; la API las usa en `/estadisticas` |

Los usuarios anteriores (`otzo_superadmin`, `otzo_usuario`, `otzo_admin`, `otzo_crud`, `otzoCrud`) ya no existen. `user1` ya tiene la contraseña que le pusiste. `developer1`, `dev1` y `usr1` siguen con una contraseña que nadie conoce.

## 8. Modelo de datos

| Requisito | Estado | Evidencia |
|---|---|---|
| MongoDB: mínimo 2 colecciones | Cumple | 4 por clúster |
| PostgreSQL: mínimo 5 tablas normalizadas | Cumple | 9 tablas |
| Llaves primarias | Cumple | Las 9 tablas |
| Llaves foráneas | Cumple | 9 |
| Índices | Cumple | 19 |

## 9. Dashboard de simulación

Está en el panel de bots, pestaña **Dashboard** (`http://localhost:3001/dashboard`).

| Requisito | Estado | Evidencia |
|---|---|---|
| Interfaz web con animación en tiempo real | Cumple | |
| Representación gráfica de Bot 1, Bot 2, Bot 3… con CRUD | Cumple | 9 robots con su operación actual y contadores READ, INSERT, UPDATE, DELETE |
| Flujo Bot → API → MongoDB → ETL → PostgreSQL | Cumple | Animado de punta a punta. Se ve también en la pestaña Panel de bots |
| Mongo: documentos totales | Cumple | |
| Mongo: documentos sincronizados | Cumple | |
| Mongo: clusters activos | Cumple | |
| Mongo: usuarios conectados | Cumple | |
| PostgreSQL: registros totales | Cumple | |
| PostgreSQL: tablas sincronizadas | Cumple | |
| PostgreSQL: errores de carga | Cumple | |
| PostgreSQL: última sincronización | Cumple | |
| Indicador Sincronizado / En ejecución / Error | Cumple | Con cuenta regresiva de la próxima corrida |

Además de lo que pide el documento, el dashboard tiene tres secciones más:

- **Pendientes por sincronizar.** El renglón «Pendientes» abre una ventana con cada movimiento que falta por copiar, el bot que lo hizo y el clúster donde se guardó.
- **Transformación del ETL.** Un documento JSON real junto a sus filas en PostgreSQL. Al pulsar un dato se ve a qué tabla fue, y hay una animación del proceso completo.
- **Historial de sincronizaciones por hora.** Las corridas agrupadas en secciones como «Sincronizaciones de las 3 p.m.».

## 10. Documentación

Cumple. Los README, este documento y `USUARIOS_Y_ESCALADO.md` están al día. El reporte en Word (`Reporte_Otzo.docx`, 21 páginas) describe la versión actual con la portada y el formato del equipo, y presenta la evidencia de cada requisito, con capturas de Atlas y el diagrama entidad relación hecho en dbdiagram.io. Hay una copia en la carpeta Descargas.

## Máquina virtual de los bots

Lo pidió el profesor. Cumple: los 9 bots corren en la máquina virtual `otzo-bots` (VirtualBox, Ubuntu 24.04 con escritorio) y consumen por HTTP la API de la PC anfitriona. Dentro de la máquina virtual no hay contraseñas de bases de datos.

## Qué falta

1. **Contraseñas de `developer1`, `dev1` y `usr1`**, si el profesor pide entrar con ellos.
2. **Límites que conviene mencionar al exponer:** Atlas no ofrece `userAdmin`; la API usa HTTP y no HTTPS; las existencias son por clúster; los clústeres 2 y 3 solo aceptan tu IP del día en que se crearon (si cambia, hay que agregar la nueva en Network Access).
