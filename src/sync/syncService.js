// Servicio de sincronizacion (ETL): MongoDB Atlas (3 clusters) -> PostgreSQL (Neon).
//
// Por cada cluster de MongoDB:
// 1. Extraer: lee solo lo que cambio desde la ultima sincronizacion de ese
//    cluster (su "marca de agua"), mas un traslape hacia atras.
// 2. Transformar: convierte cada documento en filas relacionales. Una venta
//    (un documento con su lista de articulos y el telefono del cliente) se
//    separa en 1 fila de "ventas", N filas de "venta_detalle" y, si trae
//    telefono, 1 fila de "clientes".
// 3. Cargar: INSERT o UPDATE en PostgreSQL dentro de una transaccion por
//    cluster. Si algo falla se deshace todo lo de ese cluster y su marca no avanza.
//
// Integridad:
// - Sin duplicados: cada fila usa el _id de MongoDB como llave primaria y la
//   carga ignora lo que ya existe (ON CONFLICT). Releer no duplica.
// - Sin perdidas: una venta toma su fecha antes de terminar de guardarse. El
//   traslape hace que la siguiente sincronizacion vuelva a mirar ese lapso.
// - Llaves foraneas: los productos se leen al final y sin limite superior, y
//   si una venta referencia un producto que no vino en el lote, se trae aparte.
const { ObjectId } = require('mongodb');
const config = require('../config');
const mongo = require('../db/mongo');
const { pool } = require('../db/postgres');
const { SUCURSALES } = require('../sucursales');

const LOTE = 500;
const ES_OBJECT_ID = /^[0-9a-f]{24}$/;

// Estado en memoria, para el indicador "Sincronizado / En ejecucion / Error".
const etl = { enCurso: false, inicioActual: null, corridas: 0 };

// Inserta filas por lotes y devuelve cuantas se escribieron de verdad
// (las que ya existian y se ignoraron no cuentan).
async function insertarPorLotes(cliente, filas, columnas, sql) {
  let escritas = 0;
  for (let i = 0; i < filas.length; i += LOTE) {
    const lote = filas.slice(i, i + LOTE);
    const marcadores = lote.map((_, n) => `(${Array.from({ length: columnas }, (_, c) => `$${n * columnas + c + 1}`).join(',')})`);
    const r = await cliente.query(sql(marcadores.join(',')), lote.flat());
    escritas += r.rowCount;
  }
  return escritas;
}

async function leerMarcas(cliente = pool) {
  const { rows } = await cliente.query('SELECT id, ultima_sincronizacion FROM estado_sincronizacion');
  return new Map(rows.map((r) => [r.id, r.ultima_sincronizacion]));
}

async function sincronizarCluster(c, inicio) {
  const cliente = await pool.connect();
  try {
    await cliente.query('BEGIN');
    const marca = (await leerMarcas(cliente)).get(c.id) || new Date(0);
    const desde = new Date(Math.max(0, marca.getTime() - config.syncTraslapeMs));

    // ---------- 1. Extraer ----------
    const rango = { $gt: desde, $lte: inicio };
    const docsVentas = await mongo.ventas(c.id).find({ fecha: rango }).toArray();
    const docsOperaciones = await mongo.operaciones(c.id).find({ fecha: rango }).toArray();
    // Los productos van al final y sin limite superior: asi el lote incluye la
    // version mas reciente de todo producto que aparezca en las ventas leidas.
    const docsProductos = await mongo.productos(c.id).find({ updatedAt: { $gt: desde } }).toArray();

    // Productos referenciados que no vinieron en el lote ni estan ya en PostgreSQL.
    const enLote = new Set(docsProductos.map((d) => d._id.toString()));
    const referidos = new Set();
    for (const v of docsVentas) for (const it of v.items) referidos.add(it.productoId);
    for (const o of docsOperaciones) referidos.add(o.productoId);
    const fuera = [...referidos].filter((id) => !enLote.has(id));
    if (fuera.length) {
      const { rows } = await cliente.query('SELECT id FROM productos WHERE id = ANY($1)', [fuera]);
      const yaEstan = new Set(rows.map((r) => r.id));
      const faltan = fuera.filter((id) => !yaEstan.has(id) && ES_OBJECT_ID.test(id)).map((id) => new ObjectId(id));
      if (faltan.length) docsProductos.push(...(await mongo.productos(c.id).find({ _id: { $in: faltan } }).toArray()));
    }

    // ---------- 2 y 3. Transformar y cargar ----------
    // Productos: inserta los nuevos y actualiza solo los que traen una version mas nueva.
    const productos = await insertarPorLotes(
      cliente,
      docsProductos.map((d) => [d._id.toString(), c.id, d.codigo || '', d.nombre, d.precio || 0, d.stock || 0, d.version, d.deleted === true, d.createdAt, d.updatedAt]),
      10,
      (valores) =>
        `INSERT INTO productos (id, cluster_id, codigo, nombre, precio, stock, version, eliminado, creado_en, actualizado_en)
         VALUES ${valores}
         ON CONFLICT (id) DO UPDATE SET
           codigo = EXCLUDED.codigo, nombre = EXCLUDED.nombre, precio = EXCLUDED.precio,
           stock = EXCLUDED.stock, version = EXCLUDED.version, eliminado = EXCLUDED.eliminado,
           actualizado_en = EXCLUDED.actualizado_en, sincronizado_en = now()
         WHERE productos.version < EXCLUDED.version`
    );

    // Clientes: el telefono que venia dentro de la venta pasa a su propia tabla.
    const telefonos = [...new Set(docsVentas.map((d) => d.telefonoCliente).filter(Boolean))];
    const idCliente = new Map();
    if (telefonos.length) {
      await insertarPorLotes(cliente, telefonos.map((t) => [t]), 1, (valores) =>
        `INSERT INTO clientes (telefono) VALUES ${valores} ON CONFLICT (telefono) DO NOTHING`);
      const { rows } = await cliente.query('SELECT id, telefono FROM clientes WHERE telefono = ANY($1)', [telefonos]);
      for (const r of rows) idCliente.set(r.telefono, r.id);
    }

    // Ventas: una fila por venta...
    const ventas = await insertarPorLotes(
      cliente,
      docsVentas.map((d) => [d._id.toString(), c.id, d.sucursalId, idCliente.get(d.telefonoCliente) || null, d.caja, d.cajero, d.total, d.metodoPago, d.fecha]),
      9,
      (valores) =>
        `INSERT INTO ventas (id, cluster_id, sucursal_id, cliente_id, caja, cajero, total, metodo_pago, fecha)
         VALUES ${valores} ON CONFLICT (id) DO NOTHING`
    );
    // ...y una fila por cada articulo vendido.
    const detalle = docsVentas.flatMap((d) =>
      d.items.map((it, n) => [d._id.toString(), n + 1, it.productoId, it.codigo, it.nombre, it.precio, it.cantidad, it.importe])
    );
    await insertarPorLotes(cliente, detalle, 8, (valores) =>
      `INSERT INTO venta_detalle (venta_id, renglon, producto_id, codigo, nombre, precio, cantidad, importe)
       VALUES ${valores} ON CONFLICT (venta_id, renglon) DO NOTHING`);

    const operaciones = await insertarPorLotes(
      cliente,
      docsOperaciones.map((d) => [d._id.toString(), c.id, d.tipo, d.productoId, d.cliente, d.fecha, d.descripcion || null]),
      7,
      (valores) => `INSERT INTO operaciones (id, cluster_id, tipo, producto_id, cliente, fecha, descripcion) VALUES ${valores} ON CONFLICT (id) DO NOTHING`
    );

    await cliente.query(
      `INSERT INTO estado_sincronizacion (id, ultima_sincronizacion) VALUES ($1, $2)
       ON CONFLICT (id) DO UPDATE SET ultima_sincronizacion = EXCLUDED.ultima_sincronizacion`,
      [c.id, inicio]
    );
    await cliente.query('COMMIT');
    return { cluster: c.id, resultado: 'OK', ventas, productos, operaciones, leidos: docsVentas.length + docsProductos.length + docsOperaciones.length };
  } catch (err) {
    await cliente.query('ROLLBACK').catch(() => {});
    throw err;
  } finally {
    cliente.release();
  }
}

// `origen`: 'automatica' (el programador, cada 3 minutos) o 'manual' (el boton).
async function sincronizar(origen = 'manual') {
  if (etl.enCurso) return { resultado: 'OMITIDA', motivo: 'Ya hay una sincronización en curso.' };
  etl.enCurso = true;
  const inicio = new Date();
  etl.inicioActual = inicio;

  const detalle = [];
  const errores = [];
  try {
    // Sucursales (catalogo pequeno, se carga completo).
    await insertarPorLotes(pool, SUCURSALES.map((s) => [s.id, s.nombre]), 2, (valores) =>
      `INSERT INTO sucursales (id, nombre) VALUES ${valores}
       ON CONFLICT (id) DO UPDATE SET nombre = EXCLUDED.nombre`);

    for (const c of mongo.clusters) {
      if (c.estado === 'sin_configurar') continue;
      try {
        if (c.estado !== 'conectado') throw new Error(c.error || 'sin conexión');
        detalle.push(await sincronizarCluster(c, inicio));
      } catch (err) {
        const mensaje = String(err.message).slice(0, 300);
        errores.push(`${c.nombre}: ${mensaje}`);
        detalle.push({ cluster: c.id, resultado: 'ERROR', error: mensaje, ventas: 0, productos: 0, operaciones: 0 });
      }
    }
  } catch (err) {
    errores.push(String(err.message).slice(0, 300));
  }

  const suma = (campo) => detalle.reduce((t, d) => t + (d[campo] || 0), 0);
  const resultado = errores.length ? 'ERROR' : 'OK';
  const resumen = { ventas: suma('ventas'), productos: suma('productos'), operaciones: suma('operaciones') };
  await pool
    .query(
      `INSERT INTO historial_sincronizacion (inicio, fin, ventas, productos, operaciones, resultado, error, detalle, origen)
       VALUES ($1, now(), $2, $3, $4, $5, $6, $7, $8)`,
      [inicio, resumen.ventas, resumen.productos, resumen.operaciones, resultado, errores.join(' | ') || null, JSON.stringify(detalle), origen]
    )
    .catch(() => {});

  etl.enCurso = false;
  etl.inicioActual = null;
  etl.corridas++;
  if (errores.length) return { resultado, motivo: errores.join(' | '), hasta: inicio, ...resumen, clusters: detalle };
  return { resultado, hasta: inicio, ...resumen, clusters: detalle };
}

// Cuenta lo que hay en MongoDB y aun no se copia a PostgreSQL, por cluster.
async function pendientes() {
  const marcas = await leerMarcas();
  const porCluster = await Promise.all(
    mongo.disponibles().map(async (c) => {
      const desde = marcas.get(c.id) || new Date(0);
      const [v, p, o] = await Promise.all([
        mongo.ventas(c.id).countDocuments({ fecha: { $gt: desde } }),
        mongo.productos(c.id).countDocuments({ updatedAt: { $gt: desde } }),
        mongo.operaciones(c.id).countDocuments({ fecha: { $gt: desde } }),
      ]);
      return { cluster: c.id, desde: marcas.has(c.id) ? desde : null, ventas: v, productos: p, operaciones: o, total: v + p + o };
    })
  );
  const suma = (campo) => porCluster.reduce((t, x) => t + x[campo], 0);
  const fechas = porCluster.map((x) => x.desde).filter(Boolean);
  return {
    desde: fechas.length ? new Date(Math.min(...fechas)) : null,
    ventas: suma('ventas'), productos: suma('productos'), operaciones: suma('operaciones'), total: suma('total'),
    clusters: porCluster,
  };
}

async function estado() {
  const [marcas, historial, errores] = await Promise.all([
    leerMarcas(),
    pool.query('SELECT inicio, fin, ventas, productos, operaciones, resultado, error, detalle FROM historial_sincronizacion ORDER BY id DESC LIMIT 8'),
    pool.query(`SELECT count(*)::int AS n FROM historial_sincronizacion WHERE resultado <> 'OK'`),
  ]);
  const fechas = [...marcas.values()];
  const ultima = historial.rows[0] || null;
  return {
    // Sincronizado / En ejecucion / Error
    estado: etl.enCurso ? 'en_ejecucion' : ultima && ultima.resultado !== 'OK' ? 'error' : 'sincronizado',
    enCurso: etl.enCurso,
    ultimaSincronizacion: fechas.length ? new Date(Math.max(...fechas)) : null,
    ultimoResultado: ultima ? ultima.resultado : null,
    ultimoError: ultima ? ultima.error : null,
    erroresDeCarga: errores.rows[0].n,
    marcas: [...marcas].sort((a, b) => a[0] - b[0]).map(([cluster, fecha]) => ({ cluster, ultimaSincronizacion: fecha })),
    historial: historial.rows,
  };
}

module.exports = { sincronizar, estado, pendientes, leerMarcas, etl };
