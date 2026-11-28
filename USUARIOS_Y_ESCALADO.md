# Otzo: usuarios, roles y contraseñas

Estado al 14 de noviembre de 2026. Los roles y usuarios ya existen con los nombres que pide el proyecto. `user1` ya tiene contraseña y la API trabaja con los tres clústeres. A `developer1`, `dev1` y `usr1` les pones contraseña tú cuando los necesites.

## MongoDB Atlas

Hay tres proyectos, uno por clúster. Los tres tienen los mismos roles y usuarios.

| Proyecto | Clúster | Dirección |
|---|---|---|
| sistema distribuido | Cluster0 (Cluster Mongo #1) | `cluster0.suluizl.mongodb.net` |
| otzo-cluster-2 | Cluster2 (Cluster Mongo #2) | `cluster2.txvfhwv.mongodb.net` |
| otzo-cluster-3 | Cluster3 (Cluster Mongo #3) | `cluster3.narscuc.mongodb.net` |

| Rol | Permisos sobre la base `sistema` | Usuario |
|---|---|---|
| `mongo_developer` | readWrite, dbAdmin | `developer1` |
| `mongo_user` | readWrite | `user1` |

El proyecto pide también `userAdmin` para `mongo_developer`. Atlas no lo ofrece en roles propios (solo aparecen `read`, `readWrite` y `dbAdmin`), porque ahí los usuarios se administran desde la consola.

`developer1` conserva la contraseña que Atlas generó al crearlo, que nadie guardó. El proyecto original conserva además tu usuario `diaztece_db_user`.

### La contraseña de `user1`

La API usa `user1` para conectarse a los tres clústeres. Ya está puesta: es la misma en los tres proyectos de Atlas y está escrita en `MONGODB_CONTRASENA` de `.env`. Al arrancar, la API dice `Clusters de MongoDB conectados: 3 de 3`.

Si algún día la cambias:

1. En **cada uno de los tres proyectos** de Atlas: **Database & Network Access → Database Users → user1 → EDIT → Edit Password**. Pon la **misma** contraseña en los tres y pulsa **Update User**.
2. Abre `Documents\sistema-distribuido\.env` y escríbela después de `MONGODB_CONTRASENA=`.
3. Reinicia la API: `Apagar bots.cmd` y luego `Iniciar bots.cmd`. La API solo lee `.env` al arrancar.

Si un clúster dice «Usuario o contraseña incorrectos», la contraseña de ese proyecto no coincide con la de `.env`.

`developer1` no lo usa la aplicación. Ponle contraseña igual, con Edit Password, cuando lo necesites.

### Acceso de red

- Clúster 1: abierto a cualquier IP (`0.0.0.0/0`), como lo dejaste.
- Clústeres 2 y 3: solo tu IP del 14 de noviembre (`190.61.32.15`). Si tu IP cambia, la API dirá «agrega tu IP actual en Network Access»: entra a **Network Access → Add IP Address → Add Current IP Address** en esos dos proyectos.

## PostgreSQL (Neon)

| Rol | Permisos | Usuario |
|---|---|---|
| `postgres_developer` | Login, Connect, Create, Usage, CRUD, Alter Default Privileges. Es dueño de las tablas | `dev1` |
| `postgres_user` | Login, CRUD, uso de vistas y funciones. No puede crear ni borrar tablas | `usr1` |

Se crearon con un script SQL (ya ejecutado y retirado del proyecto), que renombró los roles anteriores (`otzo_admin`, `otzo_crud`, `otzo_superadmin`, `otzo_usuario`) para conservar la propiedad de las tablas.

Para ponerles contraseña, en el **SQL Editor** de Neon:

```sql
ALTER ROLE dev1 PASSWORD 'tu-contraseña-1';
ALTER ROLE usr1 PASSWORD 'tu-contraseña-2';
```

La aplicación no usa estos usuarios: sigue conectándose con la conexión de `NEON_URL_PRINCIPAL`.

### Cómo comprobar los permisos

Conectado como `usr1`:

```sql
SELECT * FROM vista_ventas_por_sucursal;      -- funciona (vista)
SELECT * FROM ventas_por_sucursal(7);         -- funciona (función)
INSERT INTO clientes (telefono) VALUES ('9980000000');  -- funciona (CRUD)
CREATE TABLE prueba (id int);                 -- ERROR: permission denied for schema public
```

Conectado como `dev1`, el `CREATE TABLE` sí funciona (borra `prueba` después).
