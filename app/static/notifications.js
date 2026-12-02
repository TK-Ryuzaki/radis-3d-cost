const $ = id => document.getElementById(id);
function renderAlerts(alerts, english) {
  const host = $('notification-list'); host.replaceChildren();
  $('notification-count').textContent = english ? `${alerts.length} active alert${alerts.length===1?'':'s'}` : `${alerts.length} alerte${alerts.length>1?'s':''} active${alerts.length>1?'s':''}`;
  if (!alerts.length) {
    const empty = document.createElement('p'); empty.className = 'field-note';
    empty.textContent = english ? 'No active alerts.' : 'Aucune alerte active.'; host.append(empty); return;
  }
  for (const alert of alerts) {
    const row = document.createElement('article'); row.className = `notification-row notification-${alert.category}`;
    const body = document.createElement('div'); const title = document.createElement('b'); title.textContent = alert.title;
    const message = document.createElement('p'); message.textContent = alert.message;
    const time = document.createElement('small'); time.textContent = window.radisFormatDate ? window.radisFormatDate(alert.triggered_at,{dateStyle:'medium',timeStyle:'short'}) : new Date(alert.triggered_at).toLocaleString();
    body.append(title,message,time); const link = document.createElement('a'); link.className='button button-light';
    link.href = alert.target_url === '/stock' ? '/stock' : '/invoices';
    link.textContent = english ? (alert.category==='stock'?'Open stock':'Open invoices') : (alert.category==='stock'?'Voir le stock':'Voir les factures');
    row.append(body,link); host.append(row);
  }
}
async function loadNotifications() {
  const english = window.radisAuth?.language === 'en';
  $('notifications-title').textContent = english ? 'Active alerts' : 'Alertes actives';
  $('notifications-subtitle').textContent = english ? 'Stock thresholds and overdue invoices.' : 'Seuils de stock franchis et factures arrivées à échéance.';
  $('notification-status').textContent = english ? 'The worker checks alerts once a day.' : 'Le worker vérifie les alertes une fois par jour.';
  try {
    const response = await fetch('/api/notifications',{cache:'no-store'}); const result = await response.json();
    if (!response.ok) throw new Error(result.detail || (english?'Could not load alerts.':'Impossible de charger les alertes.'));
    renderAlerts(result.alerts || [],english);
  } catch(error) { $('notification-status').textContent = error.message; }
}
document.addEventListener('DOMContentLoaded',async()=>{await window.radisAuthReady;await loadNotifications();$('notifications-refresh').addEventListener('click',loadNotifications);});
