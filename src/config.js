require('dotenv').config({ quiet: true });

const NUM_CLUSTERS = 3;

// Conexion de cada cluster de MongoDB Atlas. Hay tres formas de configurarla,
// en este orden de preferencia:
//   1. MONGODB_URI_CLUSTER_n: la cadena completa de ese cluster.
//   2. MONGODB_USUARIO + MONGODB_CONTRASENA + MONGODB_HOST_n: el mismo usuario
//      (user1, rol mongo_user) en los tres clusters; la contrasena se escribe una vez.
//   3. Solo para el cluster 1: MONGODB_URI (la configuracion original).
function uriDeCluster(n) {
  const directa = process.env[`MONGODB_URI_CLUSTER_${n}`];
  if (directa) return directa;
  const host = process.env[`MONGODB_HOST_${n}`];
  const usuario = process.env.MONGODB_USUARIO;
  const contrasena = process.env.MONGODB_CONTRASENA;
  if (host && usuario && contrasena && !/^<.*>$/.test(contrasena)) {
    return `mongodb+srv://${encodeURIComponent(usuario)}:${encodeURIComponent(contrasena)}@${host}/?retryWrites=true&w=majority&appName=Otzo`;
  }
  if (n === 1 && process.env.MONGODB_URI) return process.env.MONGODB_URI;
  return null;
}

function datosDeUri(uri) {
  try {
    const u = new URL(uri);
    return { host: u.hostname, usuario: decodeURIComponent(u.username) || null };
  } catch {
    return { host: null, usuario: null };
  }
}

const clusters = Array.from({ length: NUM_CLUSTERS }, (_, i) => {
  const id = i + 1;
  const uri = uriDeCluster(id);
  const datos = uri ? datosDeUri(uri) : { host: process.env[`MONGODB_HOST_${id}`] || null, usuario: null };
  return { id, nombre: `Cluster Mongo #${id}`, uri, host: datos.host, usuario: datos.usuario };
});

const config = {
  port: Number(process.env.PORT) || 3000,
  mongoDb: process.env.MONGODB_DB || 'sistema',
  clusters,
  // Cuantos usuarios activos atiende cada cluster: 1-3 -> #1, 4-6 -> #2, 7-9 -> #3.
  capacidadCluster: Number(process.env.CAPACIDAD_CLUSTER) || 3,
  // Un cliente cuenta como "usuario activo" si hizo una peticion en este lapso.
  usuarioActivoMs: Number(process.env.USUARIO_ACTIVO_MS) || 15000,
  databaseUrl: process.env.DATABASE_URL || 'postgresql://postgres@127.0.0.1:5432/sistema',
  // Sincronizacion automatica (ETL): cada 3 minutos.
  syncCron: process.env.SYNC_CRON || '*/3 * * * *',
  // Zona horaria del programador. Por defecto, la de esta computadora.
  syncZona: process.env.SYNC_ZONA || Intl.DateTimeFormat().resolvedOptions().timeZone || 'America/Mexico_City',
  // Cada sincronizacion relee este lapso hacia atras. Una venta toma su fecha
  // antes de terminar de guardarse; sin este traslape, una sincronizacion que
  // arrancara en ese hueco la dejaria fuera para siempre. La carga ignora lo
  // repetido, asi que releer no duplica nada.
  syncTraslapeMs: (Number(process.env.SYNC_TRASLAPE_SEG) || 120) * 1000,
};

module.exports = config;
