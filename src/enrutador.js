// Escalamiento dinamico: reparte a los usuarios activos entre los clusters de MongoDB.
//
//   Usuarios activos   Cluster utilizado
//        1 - 3          Cluster Mongo #1
//        4 - 6          Cluster Mongo #2
//        7 - 9          Cluster Mongo #3
//
// La API detecta sola a los clientes: cada uno se identifica con el encabezado
// X-Cliente, y cuenta como "usuario activo" mientras siga haciendo peticiones.
// Al primer contacto se le asigna el primer cluster con lugar libre y todas sus
// operaciones se redirigen ahi. Si deja de usar la API (o avisa que se va) su
// lugar queda libre.
const config = require('./config');
const mongo = require('./db/mongo');

const CAPACIDAD = config.capacidadCluster;
const sesiones = new Map(); // cliente -> { cliente, cluster, desde, ultima, peticiones }
const totales = { peticiones: 0, lecturas: 0, escrituras: 0 };

function limpiar() {
  const limite = Date.now() - config.usuarioActivoMs;
  for (const [cliente, s] of sesiones) {
    if (s.ultima < limite) sesiones.delete(cliente);
  }
}

const enCluster = (id) => [...sesiones.values()].filter((s) => s.cluster === id);

// Primer cluster disponible con lugar. Si todos estan llenos, el menos cargado.
function elegir(antesDe = Infinity) {
  const libres = mongo.disponibles().filter((c) => c.id < antesDe);
  const conLugar = libres.find((c) => enCluster(c.id).length < CAPACIDAD);
  if (conLugar) return conLugar.id;
  if (antesDe !== Infinity || !libres.length) return null;
  return [...libres].sort((a, b) => enCluster(a.id).length - enCluster(b.id).length)[0].id;
}

// Devuelve el cluster del cliente y lo registra como usuario activo.
// `reubicable`: el cliente esta empezando una tarea nueva, asi que puede pasar
// a un cluster anterior que tenga lugar (mantiene llenos primero los primeros).
function asignar(cliente, reubicable = false) {
  limpiar();
  let s = sesiones.get(cliente);
  const sigueDisponible = s && mongo.cluster(s.cluster).estado === 'conectado';
  if (!s || !sigueDisponible) {
    const id = elegir();
    if (id === null) return null;
    s = { cliente, cluster: id, desde: new Date(), ultima: Date.now(), peticiones: s ? s.peticiones : 0 };
    sesiones.set(cliente, s);
  } else if (reubicable) {
    const anterior = elegir(s.cluster);
    if (anterior !== null) s.cluster = anterior;
  }
  s.ultima = Date.now();
  s.peticiones++;
  return s.cluster;
}

function salir(cliente) {
  return sesiones.delete(cliente);
}

// Middleware de las rutas CRUD: deja en req.cluster el cluster que le toca al cliente.
function enrutar(req, res, next) {
  const cliente = String(req.get('X-Cliente') || '').slice(0, 100);
  // Las consultas en segundo plano (X-Segundo-Plano: 1) no cuentan como actividad.
  const pasivo = req.get('X-Segundo-Plano') === '1';
  let id;
  if (!cliente || pasivo) {
    limpiar();
    const s = cliente && sesiones.get(cliente);
    const primero = mongo.disponibles()[0];
    id = s && mongo.cluster(s.cluster).estado === 'conectado' ? s.cluster : primero && primero.id;
  } else {
    id = asignar(cliente, req.get('X-Inicio-Ciclo') === '1');
  }
  if (!id) return res.status(503).json({ error: 'No hay ningún clúster de MongoDB disponible.' });

  req.cluster = id;
  req.cliente = cliente || 'anonimo';
  res.set('X-Cluster', String(id));
  totales.peticiones++;
  if (req.method === 'GET') totales.lecturas++; else totales.escrituras++;
  mongo.cluster(id).peticiones++;
  next();
}

function usuarios() {
  limpiar();
  return [...sesiones.values()]
    .sort((a, b) => a.cluster - b.cluster || a.desde - b.desde)
    .map((s) => ({ cliente: s.cliente, cluster: s.cluster, desde: s.desde, ultimaActividad: new Date(s.ultima), peticiones: s.peticiones }));
}

function resumenClusters() {
  limpiar();
  return mongo.clusters.map((c) => {
    const us = enCluster(c.id).sort((a, b) => a.desde - b.desde).map((s) => s.cliente);
    return {
      id: c.id,
      nombre: c.nombre,
      host: c.host,
      usuarioMongo: c.usuario,
      // activo: atiende usuarios; en_espera: conectado y sin usuarios.
      estado: c.estado !== 'conectado' ? c.estado : us.length ? 'activo' : 'en_espera',
      error: c.error,
      capacidad: CAPACIDAD,
      rango: `${(c.id - 1) * CAPACIDAD + 1} - ${c.id * CAPACIDAD}`,
      usuarios: us,
      peticiones: c.peticiones,
    };
  });
}

module.exports = { enrutar, asignar, salir, usuarios, resumenClusters, totales, CAPACIDAD };
