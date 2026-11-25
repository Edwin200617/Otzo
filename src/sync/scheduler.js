// Programador de tareas (scheduler): ejecuta la sincronizacion ETL de forma
// automatica cada 3 minutos (SYNC_CRON = "*/3 * * * *").
const cron = require('node-cron');
const config = require('../config');
const { sincronizar } = require('./syncService');

let tarea = null;

function iniciarProgramador() {
  // SYNC_CRON=off: este servidor no sincroniza solo (queda el boton manual).
  if (config.syncCron === 'off') {
    console.log('Sincronizacion automatica desactivada en este servidor (SYNC_CRON=off).');
    return { stop() {} };
  }
  if (!cron.validate(config.syncCron)) {
    throw new Error(`SYNC_CRON no es valido: "${config.syncCron}"`);
  }
  tarea = cron.schedule(config.syncCron, async () => {
    try {
      const r = await sincronizar('automatica');
      console.log(`[sync programada] ${r.resultado}: ${r.ventas || 0} ventas, ${r.productos || 0} productos, ${r.operaciones || 0} operaciones${r.motivo ? ' - ' + r.motivo : ''}`);
    } catch (err) {
      console.error('[sync programada] fallo:', err.message);
    }
  }, { timezone: config.syncZona });
  return tarea;
}

// Cuando toca la siguiente corrida automatica (para el dashboard).
function proximaCorrida() {
  try {
    if (tarea && typeof tarea.getNextRun === 'function') return tarea.getNextRun();
  } catch { /* se calcula abajo */ }
  // Respaldo para expresiones "*/N * * * *".
  const m = /^\*\/(\d+) \* \* \* \*$/.exec(config.syncCron);
  if (!m) return null;
  const paso = Number(m[1]) * 60000;
  return new Date(Math.floor(Date.now() / paso) * paso + paso);
}

module.exports = { iniciarProgramador, proximaCorrida };
