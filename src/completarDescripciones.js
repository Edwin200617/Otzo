// Completa los documentos que ya existian antes de guardar descripciones y hora local.
// Solo agrega o reescribe campos de texto (descripcion, fechaLocal, creadoLocal,
// actualizadoLocal, actualizadoPor, ultimoCambio) y no toca fecha, createdAt ni
// updatedAt, asi que no cambia lo que sincroniza el ETL.
// Tambien copia la descripcion de las operaciones a PostgreSQL.
// Uso: node src/completarDescripciones.js   (se puede correr varias veces)
const { conectarMongo, cerrarMongo, disponibles, ventas, productos, operaciones } = require('./db/mongo');
const { pool, prepararPostgres } = require('./db/postgres');
const d = require('./descripciones');

async function enLotes(col, operacionesBulk) {
  for (let i = 0; i < operacionesBulk.length; i += 500) await col.bulkWrite(operacionesBulk.slice(i, i + 500), { ordered: false });
}

// Convierte la descripcion de una operacion vieja en el texto corto de ultimoCambio.
function desdeOperacion(o, p) {
  const texto = o.descripcion || '';
  if (o.tipo === 'ELIMINAR') return d.ultimo.baja();
  if (o.tipo === 'CREAR') {
    const m = texto.match(/ a (\$[\d.]+), (\d+) piezas?$/);
    return m ? `Alta en el catálogo a ${m[1]} con ${m[2]} pieza${m[2] === '1' ? '' : 's'}` : 'Alta en el catálogo';
  }
  const prefijo = `Cambio en ${d.producto(p)}: `;
  if (texto.startsWith(prefijo)) return 'Cambio de ' + texto.slice(prefijo.length);
  const i = texto.indexOf('): ');
  if (i > 0) return 'Cambio de ' + texto.slice(i + 3);
  return 'Cambio de datos (en ese momento no se guardaba qué cambió)';
}

(async () => {
  await conectarMongo();
  await prepararPostgres();
  for (const c of disponibles()) {
    // Ventas: la descripcion se vuelve a escribir para que diga que se vendio.
    const vs = await ventas(c.id).find({}).toArray();
    await enLotes(ventas(c.id), vs.map((v) => ({ updateOne: { filter: { _id: v._id }, update: { $set: { descripcion: d.venta(v), fechaLocal: d.fechaLocal(v.fecha) } } } })));

    // Operaciones: de las viejas no se sabe que valores cambiaron, solo el producto.
    const ps = await productos(c.id).find({}).toArray();
    const porId = new Map(ps.map((p) => [String(p._id), p]));
    const os = await operaciones(c.id).find({ $or: [{ descripcion: { $exists: false } }, { fechaLocal: { $exists: false } }] }).toArray();
    await enLotes(operaciones(c.id), os.map((o) => {
      const p = porId.get(String(o.productoId)) || { nombre: 'producto ' + String(o.productoId).slice(-6) };
      const texto = o.descripcion || (o.tipo === 'CREAR' ? `Alta de ${d.producto(p)}` : o.tipo === 'ELIMINAR' ? d.baja(p) : `Cambio en ${d.producto(p)}`);
      return { updateOne: { filter: { _id: o._id }, update: { $set: { descripcion: texto, fechaLocal: d.fechaLocal(o.fecha) } } } };
    }));

    // Productos: quien lo cambio por ultima vez y que hizo, segun su ultimo
    // movimiento real (una operacion del catalogo o una venta que desconto stock).
    const ultimaOp = new Map();
    for (const o of await operaciones(c.id).find({}, { projection: { productoId: 1, tipo: 1, cliente: 1, fecha: 1, descripcion: 1 } }).toArray()) {
      const k = String(o.productoId);
      if (!ultimaOp.has(k) || o.fecha > ultimaOp.get(k).fecha) ultimaOp.set(k, o);
    }
    const ultimaVenta = new Map();
    for (const v of vs) {
      for (const it of v.items || []) {
        const k = String(it.productoId);
        if (!ultimaVenta.has(k) || v.fecha > ultimaVenta.get(k).v.fecha) ultimaVenta.set(k, { v, cantidad: it.cantidad });
      }
    }
    let sinHistoria = 0;
    const cambiosProductos = ps.filter((p) => !p.actualizadoPor || !p.ultimoCambio || !p.creadoLocal).map((p) => {
      const k = String(p._id);
      const o = ultimaOp.get(k);
      const uv = ultimaVenta.get(k);
      let por, texto;
      if (uv && (!o || uv.v.fecha > o.fecha)) { por = uv.v.cliente; texto = d.ultimo.venta(uv.v._id, uv.cantidad, p.stock + uv.cantidad); }
      else if (o) { por = o.cliente; texto = desdeOperacion(o, p); }
      else { sinHistoria++; por = 'carga-inicial'; texto = 'Alta con la carga inicial del catálogo'; }
      return { updateOne: { filter: { _id: p._id }, update: { $set: {
        actualizadoPor: p.actualizadoPor || por, ultimoCambio: p.ultimoCambio || texto,
        creadoLocal: d.fechaLocal(p.createdAt), actualizadoLocal: d.fechaLocal(p.updatedAt),
      } } } };
    });
    await enLotes(productos(c.id), cambiosProductos);

    // La descripcion de las operaciones tambien en PostgreSQL (solo filas que aun no la tienen)
    const todas = await operaciones(c.id).find({}, { projection: { descripcion: 1 } }).toArray();
    const ids = todas.map((o) => String(o._id)), descs = todas.map((o) => o.descripcion || null);
    const r = await pool.query(
      `UPDATE operaciones o SET descripcion = v.d FROM unnest($1::text[], $2::text[]) AS v(id, d)
       WHERE o.id = v.id AND o.descripcion IS NULL AND v.d IS NOT NULL`, [ids, descs]);
    console.log(`Cluster Mongo #${c.id}: ${vs.length} ventas, ${os.length} operaciones y ${cambiosProductos.length} productos completados (${sinHistoria} sin movimientos, de la carga inicial). ${r.rowCount} filas en PostgreSQL.`);
  }
  await cerrarMongo();
  await pool.end();
})().catch((e) => { console.error('Error:', e.message); process.exit(1); });
