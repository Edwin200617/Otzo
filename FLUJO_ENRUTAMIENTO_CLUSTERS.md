# Flujo de conexión y asignación de clústeres MongoDB

## Diferencia entre host y clúster

- **Clúster**: la instancia o despliegue de MongoDB Atlas al que se conecta la aplicación. En este proyecto hay tres, identificados como `Cluster Mongo #1`, `#2` y `#3`.
- **Host**: la dirección de red que permite localizar un clúster. Por ejemplo, en `.env.example`, `MONGODB_HOST_1` contiene una dirección similar a `cluster0.xxxxx.mongodb.net`.

El host no es otro clúster: es la dirección para conectarse a ese clúster. Por eso las variables del archivo `.env` se llaman `MONGODB_HOST_1`, `_2` y `_3`, sin incluir la palabra `CLUSTER`.

## 1. Configuración en `aplicacion/configuracion.py`

1. `CANTIDAD_CLUSTERES` indica que el proyecto prepara tres clústeres.
2. `DATOS_CLUSTERES` recorre los números 1, 2 y 3 y, para cada uno, llama a `_datos_de_cluster(numero)`.
3. `_datos_de_cluster()` arma la conexión con `MONGODB_HOST_n`, `MONGODB_USUARIO` y `MONGODB_CONTRASENA` (el mismo usuario y contraseña en los tres clústeres). Si falta alguno, ese clúster queda «sin configurar».
4. Cada clúster guarda su nombre, su host y su usuario, que se muestran en el resumen.
5. La configuración también establece `NOMBRE_BASE_MONGO` (variable `MONGODB_BASE`) y dos valores fijos: `CAPACIDAD_POR_CLUSTER` (`[33, 33, 34]`: usuarios 1-33 al #1, 34-66 al #2 y 67-100 al #3) y `SEGUNDOS_USUARIO_ACTIVO` (15 segundos sin peticiones para dejar de contar a un cliente).

`.env.example` muestra los nombres de las variables. Las direcciones y credenciales reales se configuran en `.env`; no se deben publicar ni guardar en el documento.

En resumen, `configuracion.py` centraliza los ajustes que usan las demás partes del programa. No conecta a MongoDB ni decide qué clúster atiende a cada cliente: `conexion_mongo.py` usa su configuración para conectarse y `enrutador_clusteres.py` usa la lista de clústeres y la capacidad para asignar peticiones.

## 2. Conexión en `aplicacion/conexion_mongo.py`

1. El módulo crea un objeto `ClusterMongo` para cada clúster configurado (la lista `CLUSTERES`) con su estado inicial.
2. Al arrancar, `iniciar_api.py` llama a `conectar_mongo()`.
3. `conectar_mongo()` intenta conectar los tres clústeres a la vez, cada uno con `conectar_cluster()`.
4. `conectar_cluster()` crea un `MongoClient`, se conecta al host, selecciona la base configurada, comprueba la conexión con `ping` y, si el clúster está vacío, le carga las sucursales y el catálogo base (`cargar_datos_base()`).
5. Los clústeres conectados quedan disponibles en `clusteres_disponibles()`. Si falla alguno, se marca el error y se vuelve a intentar cada 30 segundos.

La conexión establece qué clústeres están disponibles. La asignación de clientes a esos clústeres ocurre después, en `aplicacion/enrutador_clusteres.py`.

### ¿A qué parte de `conexion_mongo.py` llega la petición?

La petición HTTP no llega directamente a `conexion_mongo.py`. Primero pasa por `asignar_cluster()` (en `peticion_actual.py`) y luego por la ruta correspondiente, en `rutas_productos.py` o `rutas_ventas.py`. Esa ruta llama a la función de colección con el número que dejó `asignar_cluster()` en `g.cluster`.

Por ejemplo, una consulta de productos ejecuta `coleccion_productos(g.cluster)`; una venta usa `coleccion_ventas(g.cluster)`. En `conexion_mongo.py`:

1. `coleccion_productos(id)` o `coleccion_ventas(id)` llama a `coleccion(id, nombre)`.
2. `coleccion()` obtiene el objeto del clúster con `cluster_por_id(id)`, que lo toma de la lista (`CLUSTERES[id - 1]`).
3. Si el clúster no está conectado, `coleccion()` lanza `ClusterNoDisponible` y la API responde 503.
4. Si está conectado, devuelve `cluster.base[nombre]`. A partir de ahí, la ruta ejecuta operaciones como `find()`, `insert_one()` o `find_one_and_update()` sobre esa colección.

Por tanto, el enrutador no envía la petición HTTP a `conexion_mongo.py`: le pasa a la ruta el número del clúster en `g.cluster`, y la ruta usa ese número para acceder a la colección del clúster correcto.

## 3. Petición y selección en `aplicacion/enrutador_clusteres.py`

### ¿Dónde entran las peticiones?

Las peticiones HTTP llegan primero a la aplicación Flask que arma `crear_aplicacion()` en `aplicacion/servidor_api.py`. Ahí se registran las rutas que usan el enrutador:

- `GET` y `POST /api/productos`, `PUT /api/productos/<id>`, `PATCH /api/productos/<id>/stock` y `DELETE /api/productos/<id>`, en `rutas_productos.py`.
- `GET` y `POST /api/ventas`, en `rutas_ventas.py`.

Cada uno de esos dos grupos de rutas (un *Blueprint* de Flask) registra `asignar_cluster()` para que corra **antes** de cada ruta y `anotar_cluster_en_respuesta()` para que corra **después**. Por ejemplo, `GET /api/productos` primero pasa por `asignar_cluster()` y después llega a `listar_productos()`.

Las rutas de monitoreo (`rutas_monitoreo.py`) se registran por separado, en `/` y en `/api`; no pasan por la asignación. `POST /api/sesion/salir` también es una ruta independiente y llama directamente a `liberar_lugar()`.

### Cómo se asigna el clúster para la petición

El orden completo tiene dos fases:

1. **Al arrancar:** `configuracion.py` carga los ajustes; `conectar_mongo()` abre las conexiones.
2. **Por cada petición de productos o ventas:** Flask recibe la URL; `asignar_cluster()` obtiene el clúster con `cluster_para_peticion()` y la ruta usa esa conexión para consultar o escribir.

### Flujo de una petición con `X-Cliente`

1. **`asignar_cluster()`** lee `X-Cliente`, `X-Segundo-Plano` y `X-Inicio-Ciclo` y llama a **`cluster_para_peticion()`**.
2. Para una petición normal que incluye `X-Cliente`, `cluster_para_peticion()` llama a **`_asignar(cliente, puede_reubicarse)`**. `puede_reubicarse` es verdadero si `X-Inicio-Ciclo` vale `1`.
3. **`_asignar()`** llama a **`_quitar_inactivos()`**, que elimina las sesiones cuya última actividad superó `SEGUNDOS_USUARIO_ACTIVO` (15 segundos).
4. Si el cliente ya tiene una sesión en un clúster conectado, conserva esa asignación. Así, las peticiones del cliente siguen llegando al mismo clúster.
5. Si es un cliente nuevo o su clúster dejó de estar conectado, `_asignar()` llama a **`_elegir_cluster()`**.
6. **`_elegir_cluster()`** revisa los clústeres conectados y cuenta los usuarios de cada uno con **`_usuarios_en(id)`**:
   - Devuelve el primer clúster conectado que tenga menos usuarios activos que su propia capacidad (33, 33 o 34).
   - Si no queda ninguno con espacio, devuelve el que esté menos lleno en proporción a su capacidad.
   - Si no hay clústeres conectados, devuelve `None`.
7. `_asignar()` guarda o actualiza la sesión del cliente: clúster, fecha de inicio, última actividad y número de peticiones.
8. `cluster_para_peticion()` suma la petición a los contadores y devuelve el número del clúster. `asignar_cluster()` lo guarda en `g.cluster`; al terminar, `anotar_cluster_en_respuesta()` lo añade a la respuesta como `X-Cluster`.
9. Si no se pudo elegir un clúster, `asignar_cluster()` responde con HTTP 503 y la ruta no se ejecuta.

Todo esto ocurre con un candado (`_candado`), porque la API atiende varias peticiones a la vez en distintos hilos y dos bots no deben ocupar el mismo último lugar.

**La selección mide usuarios activos, no el volumen de peticiones ni el tráfico de red.** Si hay empate, el orden de la lista favorece al clúster con el número menor.

### Peticiones pasivas o sin `X-Cliente`

Si no hay `X-Cliente` o la petición trae `X-Segundo-Plano: 1`, `cluster_para_peticion()` no registra una sesión nueva. Quita las sesiones vencidas y usa el clúster de la sesión existente (si la hay); si no, el primer clúster disponible.

### Reubicación con `X-Inicio-Ciclo: 1`

Si el cliente ya tiene asignación y comienza un ciclo nuevo, `_asignar()` le pide a `_elegir_cluster(solo_anteriores_a=...)` un clúster anterior al actual que todavía tenga espacio. Si no lo hay, conserva el actual.

## 4. Otras funciones del enrutador

- **`liberar_lugar(cliente)`** elimina la sesión del cliente. Se invoca desde `POST /api/sesion/salir`.
- **`usuarios_activos()`** quita las sesiones vencidas y devuelve los clientes activos. La usa `/usuarios`.
- **`resumen_de_clusteres()`** prepara el estado, host, capacidad, rango, usuarios y peticiones de cada clúster. La usan `/clusters` y `/metrics`.
- **`TOTALES_DE_PETICIONES`** cuenta peticiones, lecturas y escrituras; `/metrics` las muestra.
- **`CAPACIDAD_TOTAL`** es la suma de las capacidades (100).

Las rutas de monitoreo también responden bajo `/api`, por ejemplo `GET /clusters` y `GET /api/clusters`.

## Resumen

```text
.env -> configuracion.py lee los ajustes y arma la lista de clústeres
Arranque -> conexion_mongo.conectar_mongo() se conecta a los tres clústeres
Petición HTTP -> Flask recibe la petición
  -> Para productos y ventas: asignar_cluster() llama a cluster_para_peticion()
  -> _asignar() conserva la sesión o busca un clúster con _elegir_cluster()
  -> g.cluster le dice a la ruta qué clúster usar
  -> rutas_productos.py o rutas_ventas.py llama a coleccion_productos(id) o coleccion_ventas(id)
  -> conexion_mongo.py devuelve la colección de ese clúster
  -> MongoDB ejecuta la consulta o escritura
  -> La respuesta lleva X-Cluster con el número del clúster
```
