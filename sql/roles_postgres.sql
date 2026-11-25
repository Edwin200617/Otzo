-- Roles y usuarios de PostgreSQL (Neon) que pide el proyecto.
--
--   Rol                 Permisos
--   postgres_developer  Login, Connect, Create, Usage, CRUD, Alter Default Privileges
--   postgres_user       Login, CRUD, uso de vistas y funciones
--
--   Usuario  Rol
--   dev1     postgres_developer
--   usr1     postgres_user
--
-- Se puede ejecutar las veces que haga falta. Si existen los roles de la
-- version anterior (otzo_admin, otzo_crud, otzo_superadmin, otzo_usuario) los
-- renombra, para conservar la propiedad de las tablas y sus permisos.
-- Las contrasenas no van aqui: se ponen aparte con
--   ALTER ROLE dev1 PASSWORD '...';   ALTER ROLE usr1 PASSWORD '...';

DO $$
DECLARE
  par record;
BEGIN
  FOR par IN SELECT * FROM (VALUES
      ('otzo_admin', 'postgres_developer'),
      ('otzo_crud', 'postgres_user'),
      ('otzo_superadmin', 'dev1'),
      ('otzo_usuario', 'usr1')) AS t(anterior, nuevo)
  LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = par.anterior)
       AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = par.nuevo) THEN
      EXECUTE format('ALTER ROLE %I RENAME TO %I', par.anterior, par.nuevo);
    ELSIF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = par.nuevo) THEN
      EXECUTE format('CREATE ROLE %I', par.nuevo);
    END IF;
  END LOOP;
END $$;

-- Login
ALTER ROLE postgres_developer LOGIN;
ALTER ROLE postgres_user LOGIN;
ALTER ROLE dev1 LOGIN NOCREATEROLE;
ALTER ROLE usr1 LOGIN;

-- Usuarios -> roles
GRANT postgres_developer TO dev1;
GRANT postgres_user TO usr1;

-- ---------- postgres_developer ----------
-- Connect y Create (base de datos), Usage y Create (esquema)
DO $$ BEGIN
  EXECUTE format('GRANT CONNECT, CREATE ON DATABASE %I TO postgres_developer', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO postgres_user', current_database());
END $$;
GRANT USAGE, CREATE ON SCHEMA public TO postgres_developer;
-- CRUD
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO postgres_developer;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO postgres_developer;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO postgres_developer;

-- ---------- postgres_user ----------
-- CRUD, sin poder crear ni borrar tablas
GRANT USAGE ON SCHEMA public TO postgres_user;
REVOKE CREATE ON SCHEMA public FROM postgres_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO postgres_user;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO postgres_user;
-- Uso de vistas y funciones (las vistas entran en "ALL TABLES")
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO postgres_user;

-- ---------- Alter Default Privileges ----------
-- Lo que se cree despues (por la aplicacion o por postgres_developer) nace ya
-- con estos permisos.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO postgres_developer, postgres_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO postgres_developer, postgres_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT EXECUTE ON FUNCTIONS TO postgres_developer, postgres_user;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres_developer IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO postgres_user;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres_developer IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO postgres_user;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres_developer IN SCHEMA public
  GRANT EXECUTE ON FUNCTIONS TO postgres_user;

-- Las tablas nuevas quedan con el mismo dueno que las demas.
ALTER TABLE clusters OWNER TO postgres_developer;
ALTER TABLE clientes OWNER TO postgres_developer;
