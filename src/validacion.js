// Validacion estricta de entradas: el servidor revisa todo lo que recibe y
// nunca confia en el cliente.

const LETRA = 'A-Za-zÁÉÍÓÚÜÑáéíóúüñ';
// Solo letras, con un espacio entre palabras (para nombres de personas).
const RE_SOLO_LETRAS = new RegExp(`^[${LETRA}]+(?: [${LETRA}]+)*$`);
// Letras, numeros y puntuacion basica (para nombres de productos).
const RE_NOMBRE_PRODUCTO = new RegExp(`^[${LETRA}0-9]+(?:[ .,\\-/%][${LETRA}0-9]+|[.%])*$`);

const aTexto = (v) => (typeof v === 'number' ? String(v) : v);

// Entero sin signo, sin letras ni decimales, dentro de [min, max]. Devuelve null si no cumple.
function entero(v, min, max) {
  const s = aTexto(v);
  if (typeof s !== 'string' || !/^\d{1,9}$/.test(s)) return null;
  const n = Number(s);
  return n >= min && n <= max ? n : null;
}

// Cantidad de dinero: hasta `maxEnteros` digitos y maximo 2 decimales.
// Devuelve el valor en centavos (entero) para no perder precision, o null.
function centavos(v, maxEnteros) {
  const s = aTexto(v);
  if (typeof s !== 'string' || !new RegExp(`^\\d{1,${maxEnteros}}(?:\\.\\d{1,2})?$`).test(s)) return null;
  const [ent, dec = ''] = s.split('.');
  return Number(ent) * 100 + Number(dec.padEnd(2, '0'));
}

// Exactamente `n` digitos (codigo de barras, telefono).
function digitosExactos(v, n) {
  return typeof v === 'string' && new RegExp(`^\\d{${n}}$`).test(v) ? v : null;
}

function soloLetras(v, min, max) {
  if (typeof v !== 'string') return null;
  const s = v.trim();
  return s.length >= min && s.length <= max && RE_SOLO_LETRAS.test(s) ? s : null;
}

function nombreProducto(v, min, max) {
  if (typeof v !== 'string') return null;
  const s = v.trim();
  return s.length >= min && s.length <= max && RE_NOMBRE_PRODUCTO.test(s) ? s : null;
}

module.exports = { entero, centavos, digitosExactos, soloLetras, nombreProducto };
