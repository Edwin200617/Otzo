// Textos legibles que se guardan junto a cada documento de MongoDB, para que al
// abrirlo en Atlas se entienda que se hizo y a que hora (hora local, no UTC).
//
// La fecha real sigue guardandose como Date en UTC (campos fecha, createdAt y
// updatedAt): con ella trabajan el ETL y las consultas. Los campos de texto en
// hora local (fechaLocal, creadoLocal, actualizadoLocal) son solo para leer.
const config = require('./config');

const ZONA = config.syncZona; // la zona horaria de la PC, America/Cancun

const formato = new Intl.DateTimeFormat('sv-SE', {
  timeZone: ZONA, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

// 2026-11-20 15:19:57 (en la zona de la PC)
const fechaLocal = (fecha = new Date()) => formato.format(fecha);

const dinero = (n) => '$' + Number(n || 0).toFixed(2);
const producto = (p) => `${p.nombre}${p.codigo ? ` (${p.codigo})` : ''}`;
const piezas = (n) => `${n} pieza${n === 1 ? '' : 's'}`;
const vendidas = (n) => (n === 1 ? 'se vendió 1 pieza' : `se vendieron ${n} piezas`);
// Folio corto de una venta: los ultimos 8 caracteres de su _id.
const folio = (id) => String(id).slice(-8).toUpperCase();

// Lo que cambio entre dos versiones de un producto.
function partes(antes, despues) {
  const p = [];
  if (antes.nombre !== despues.nombre) p.push(`nombre de «${antes.nombre}» a «${despues.nombre}»`);
  if ((antes.codigo || '') !== (despues.codigo || '')) p.push(`código de ${antes.codigo || 'ninguno'} a ${despues.codigo}`);
  if (Number(antes.precio) !== Number(despues.precio)) p.push(`precio de ${dinero(antes.precio)} a ${dinero(despues.precio)}`);
  if (Number(antes.stock) !== Number(despues.stock)) p.push(`existencia de ${antes.stock} a ${piezas(despues.stock)}`);
  return p.length ? p.join(', ') : 'sin cambios en los datos';
}

// Operaciones del catalogo (coleccion operaciones)
const alta = (p) => `Alta de ${producto(p)} a ${dinero(p.precio)}, ${piezas(p.stock)}`;
const baja = (p) => `Baja de ${producto(p)}`;
const cambio = (antes, despues) => `Cambio en ${producto(despues)}: ${partes(antes, despues)}`;

// Ventas: que se vendio, cuanto, donde y quien cobro.
const articulos = (items) => (items || []).reduce((t, it) => t + (it.cantidad || 0), 0);
const lista = (items) => (items || []).map((it) => `${it.cantidad} × ${it.nombre} (${dinero(it.importe)})`).join(', ');
function venta(v) {
  const n = articulos(v.items);
  const pago = v.metodoPago === 'tarjeta' ? 'con tarjeta' : 'en efectivo';
  return `Venta de ${n} artículo${n === 1 ? '' : 's'} por ${dinero(v.total)} en ${v.sucursalNombre || v.sucursalId}, caja ${v.caja}, cobrada ${pago} por ${v.cajero}: ${lista(v.items)}`;
}

// Ultimo cambio de un producto (campo ultimoCambio de la coleccion productos).
// Sin el nombre, porque ya esta en el mismo documento.
const ultimo = {
  alta: (p) => `Alta en el catálogo a ${dinero(p.precio)} con ${piezas(p.stock)}`,
  cambio: (antes, despues) => `Cambio de ${partes(antes, despues)}`,
  baja: () => 'Baja del catálogo',
  venta: (idVenta, cantidad, stockAntes) => `Venta ${folio(idVenta)}: ${vendidas(cantidad)}, existencia de ${stockAntes} a ${piezas(stockAntes - cantidad)}`,
  devolucion: (cantidad) => `Se regresaron ${piezas(cantidad)} porque la venta no se completó por falta de existencia de otro producto`,
};

module.exports = { ZONA, fechaLocal, dinero, producto, folio, vendidas, alta, baja, cambio, venta, lista, articulos, ultimo };
