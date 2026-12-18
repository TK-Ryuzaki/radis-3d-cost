const $=id=>document.getElementById(id);
let budget={language:'fr',invoice_page:1,purchase_page:1},requestNumber=0,searchTimer;
let stockSummaryState={source:'',summary:null,error:'',status:'idle',updatedAt:null},stockSummaryRequest=null,stockSummaryRequestId=0,stockSummaryLoaded=false;
const isEnglish=()=>budget.language==='en';
const locale=()=>isEnglish()?'en-GB':'fr-BE';
const money=(amount,currency='EUR')=>new Intl.NumberFormat(locale(),{style:'currency',currency}).format(Number(amount||0));
const compact=(amount)=>new Intl.NumberFormat(locale(),{notation:'compact',maximumFractionDigits:1}).format(Number(amount||0));
const tr=(fr,en)=>isEnglish()?en:fr;
const dateText=(value,withTime=false)=>window.radisFormatDate?window.radisFormatDate(value,withTime?{dateStyle:'short',timeStyle:'short'}:{dateStyle:'medium'}):(value?new Date(value).toLocaleDateString(locale()):'—');

function translateBudget(){
  const en=isEnglish();document.documentElement.lang=en?'en':'fr';
  const map={
    'SUIVI FINANCIER':'FINANCIAL OVERVIEW','Dépenses de stock et recettes de facturation hors TVA.':'Inventory spending and invoice revenue excluding VAT.',
    'Période observée':'Observation period','Par défaut, l’année civile complète en cours.':'The current full calendar year is selected by default.','Du mois':'From month','Au mois':'To month','Appliquer':'Apply',
    'Achats de stock cumulés':'Total inventory purchases','Factures payées HT':'Paid invoices excl. VAT','Factures en attente HT':'Pending invoices excl. VAT','TVA des factures émises':'VAT on issued invoices',
    'Valeur estimée du stock matériel':'Estimated material stock value','Quantité en stock × coût unitaire enregistré.':'On-hand quantity × recorded unit cost.',
    'Achats de stock':'Inventory purchases','Montants d’achat enregistrés par mois, en euros.':'Recorded purchase amounts per month, in euros.','Factures par mois':'Invoices per month',
    'Parc machines':'Printers','Prix d’achat configurés dans les paramètres machine.':'Purchase prices configured in printer settings.','Valeur d’achat totale':'Total purchase value','Prix d’achat':'Purchase price',
    'Montants hors TVA, payés et en attente, par devise.':'Amounts excluding VAT, paid and pending, by currency.','Devise du graphique':'Chart currency','Payées HT':'Paid excl. VAT','En attente HT':'Pending excl. VAT',
    'Factures émises':'Issued invoices','Recherche et filtrez sans charger tout l’historique à la fois.':'Search and filter without loading the entire history at once.',
    'Rechercher une facture':'Search invoices','Référence ou client':'Reference or customer','État':'Status','Tous les états':'All statuses','En retard':'Overdue','Payée':'Paid','Annulée':'Cancelled',
    'Référence':'Reference','Client':'Customer','Date d’échéance':'Due date','Montant HT':'Amount excl. VAT','TVA':'VAT','Précédent':'Previous','Suivant':'Next',
    'Historique des achats de stock':'Inventory purchase history','Les entrées sont affichées par pages de 25 mouvements.':'Purchases are shown 25 records per page.','Rechercher un achat':'Search purchases',
    'Élément, référence ou auteur':'Item, reference or user','Date':'Date','Élément':'Item','Quantité':'Quantity','Auteur':'User','Coût':'Cost',
    'Projet par RADIS Laboratory':'Project by RADIS Laboratory','Les tarifs catalogues restent des estimations; vérifiez le prix final auprès du fournisseur.':'Catalogue prices are estimates; verify the final price with the supplier.'
  };
  const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  while(walker.nextNode()){
    const node=walker.currentNode;if(node.__budgetFr===undefined)node.__budgetFr=node.nodeValue;
    const key=node.__budgetFr.trim(),translated=en?map[key]:Object.fromEntries(Object.entries(map).map(([fr,english])=>[english,fr]))[key];
    if(translated)node.nodeValue=node.__budgetFr.replace(key,translated);
  }
  const attributes={'Achats de stock mensuels':'Monthly inventory purchases','Factures mensuelles':'Monthly invoices','Logo':'Logo'};
  for(const node of document.querySelectorAll('[title],[aria-label],[alt]'))for(const attribute of ['title','aria-label','alt'])if(node.hasAttribute(attribute)){const original=node.getAttribute(attribute);if(attributes[original])node.setAttribute(attribute,attributes[original]);}
  $('budget-heading').textContent='Budget';
  $('budget-subtitle').textContent=tr('Dépenses de stock et recettes de facturation hors TVA.','Inventory spending and invoice revenue excluding VAT.');
  $('budget-expense-label').textContent=tr('Achats de stock cumulés','Total inventory purchases');
  $('budget-paid-label').textContent=tr('Factures payées HT','Paid invoices excl. VAT');
  $('budget-pending-label').textContent=tr('Factures en attente HT','Pending invoices excl. VAT');
  $('budget-vat-label').textContent=tr('TVA des factures émises','VAT on issued invoices');
  $('budget-material-stock-value-label').textContent=tr('Valeur estimée du stock matériel','Estimated material stock value');
  $('budget-material-stock-value-note').textContent=tr('Quantité en stock × coût unitaire enregistré.','On-hand quantity × recorded unit cost.');
  $('budget-machine-title').textContent=tr('Parc machines','Printers');
  $('budget-machine-subtitle').textContent=tr('Prix d’achat configurés dans les paramètres machine.','Purchase prices configured in printer settings.');
  $('budget-machine-total-label').textContent=tr('Valeur d’achat totale','Total purchase value');
  $('expense-chart-title').textContent=tr('Achats de stock','Inventory purchases');
  $('expense-chart-subtitle').textContent=tr('Montants d’achat enregistrés par mois, en euros.','Recorded purchase amounts per month, in euros.');
  $('invoice-chart-title').textContent=tr('Factures par mois','Invoices per month');
  $('invoice-chart-subtitle').textContent=tr('Montants hors TVA, payés et en attente, par devise.','Amounts excluding VAT, paid and pending, by currency.');
  $('budget-invoice-title').textContent=tr('Factures émises','Issued invoices');
  $('budget-invoice-subtitle').textContent=tr('Recherche et filtrez sans charger tout l’historique à la fois.','Search and filter without loading the entire history at once.');
  $('budget-purchase-title').textContent=tr('Historique des achats de stock','Inventory purchase history');
  $('budget-purchase-subtitle').textContent=tr('Les entrées sont affichées par pages de 25 mouvements.','Purchases are shown 25 records per page.');
  $('budget-refresh').textContent=tr('Actualiser','Refresh');
  $('budget-period-title').textContent=tr('Période observée','Observation period');
  $('budget-period-description').textContent=tr('Par défaut, l’année civile complète en cours.','The current full calendar year is selected by default.');
  $('budget-period-apply').textContent=tr('Appliquer','Apply');
  $('invoice-search').placeholder=tr('Référence ou client','Reference or customer');
  $('purchase-search').placeholder=tr('Élément, référence ou auteur','Item, reference or user');
}

function localToday(){
  const now=window.radisNow?window.radisNow():new Date(),zone=window.radisTimeZone||'Europe/Brussels';
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(now);
  const values=Object.fromEntries(parts.filter(part=>part.type!=='literal').map(part=>[part.type,part.value]));return `${values.year}-${values.month}-${values.day}`;
}
function invoiceStatus(item){return item.status==='unpaid'&&item.due_date&&item.due_date<localToday()?'overdue':item.status||'unpaid';}
function emptyRow(host,columns,message){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=columns;cell.className='stock-empty';cell.textContent=message;row.append(cell);host.append(row);}
function fillCurrencySelect(){
  const select=$('budget-chart-currency'),currencies=budget.monthly?.available_currencies||[];
  const selected=currencies.includes(select.value)?select.value:(currencies.includes(budget.currency)?budget.currency:(currencies[0]||'EUR'));
  select.replaceChildren(...currencies.map(currency=>new Option(currency,currency)));
  if(!currencies.length)select.add(new Option(budget.currency||'EUR',budget.currency||'EUR'));
  select.value=selected;
}
function drawChart(host,summaryHost,months,series,currency='EUR'){
  host.replaceChildren();
  const maxValue=Math.max(0,...series.flatMap(item=>item.values.map(Number))),scaleMax=maxValue||1;
  const summary=series.flatMap(item=>item.values.map(Number)).reduce((sum,value)=>sum+value,0);
  summaryHost.textContent=`${tr('Total sur la période','Period total')} · ${money(summary,currency)}`;
  const layout=document.createElement('div');layout.className='budget-chart-layout';
  const scale=document.createElement('div');scale.className='budget-chart-scale';
  for(const value of [scaleMax,scaleMax/2,0]){const label=document.createElement('span');label.textContent=money(value,currency);scale.append(label);}
  const plot=document.createElement('div');plot.className='budget-chart-plot';plot.style.minWidth=`${Math.max(540,months.length*58)}px`;
  for(let index=0;index<months.length;index++){
    const month=months[index],column=document.createElement('div');column.className='budget-chart-column';
    const bars=document.createElement('div');bars.className='budget-chart-bars';
    const accessible=[];
    for(const item of series){
      const value=Number(item.values[index]||0),slot=document.createElement('div');slot.className='budget-chart-bar-item';
      const valueLabel=document.createElement('span');valueLabel.className='budget-chart-value';valueLabel.textContent=value>0?compact(value):'';
      const bar=document.createElement('i');bar.className='budget-chart-bar';bar.style.backgroundColor=item.color;
      bar.style.height=value>0?`${Math.max(2,Math.round(value/scaleMax*132))}px`:'0px';
      bar.title=`${item.label} · ${month}: ${money(value,currency)}`;bar.setAttribute('aria-hidden','true');
      accessible.push(`${item.label} ${money(value,currency)}`);slot.append(valueLabel,bar);bars.append(slot);
    }
    const date=new Date(`${month}-15T12:00:00Z`),monthLabel=document.createElement('span');monthLabel.className='budget-chart-month';
    monthLabel.textContent=new Intl.DateTimeFormat(locale(),{month:'short',year:months.length>12?'2-digit':undefined,timeZone:'UTC'}).format(date);monthLabel.title=month;
    column.setAttribute('aria-label',`${month}: ${accessible.join(', ')}`);column.append(bars,monthLabel);plot.append(column);
  }
  layout.append(scale,plot);host.append(layout);
  host.setAttribute('aria-label',series.map(item=>item.label).join(', '));
}
function renderCharts(){
  const monthly=budget.monthly||{months:[],expenses_eur:[],invoices:{}};
  drawChart($('expense-chart'),$('expense-chart-summary'),monthly.months||[],[{label:tr('Achats de stock','Inventory purchases'),values:monthly.expenses_eur||[],color:'#137a78'}],'EUR');
  const currency=$('budget-chart-currency').value||budget.currency||'EUR',invoiceSeries=monthly.invoices?.[currency]||{paid:[],pending:[]};
  drawChart($('invoice-chart'),$('invoice-chart-summary'),monthly.months||[],[
    {label:tr('Factures payées HT','Paid invoices excl. VAT'),values:invoiceSeries.paid||[],color:'#137a78'},
    {label:tr('Factures en attente HT','Pending invoices excl. VAT'),values:invoiceSeries.pending||[],color:'#e9a23b'}
  ],currency);
}
function sumByCurrency(status){
  const totals=budget.invoice_totals||{};
  return Object.entries(totals).filter(([,values])=>Number(values[status]||0)!==0).map(([currency,values])=>money(values[status],currency)).join(' · ')||money(0,budget.currency||'EUR');
}
function renderMetrics(){
  $('budget-expenses').textContent=money(budget.expense_total_eur,'EUR');
  $('budget-paid').textContent=sumByCurrency('paid');$('budget-pending').textContent=sumByCurrency('pending');$('budget-vat').textContent=sumByCurrency('vat');
  $('budget-material-stock-value').textContent=money(budget.material_stock_value_eur,'EUR');
  const currencyList=Object.keys(budget.invoice_totals||{}).join(' · ')||budget.currency||'EUR';
  $('budget-paid-currency').textContent=currencyList;$('budget-pending-currency').textContent=currencyList;$('budget-vat-currency').textContent=currencyList;
  const remote=budget.stock_source==='tigersystem',stock=stockSummaryState.source===budget.stock_source?stockSummaryState.summary:null;
  $('budget-stock-value-label').textContent=remote?tr('Valeur estimée du stock filament (HT)','Estimated filament stock value (excl. VAT)'):tr('Valeur estimée du stock filament','Estimated filament stock value');
  if(!stock){
    $('budget-stock-value').textContent='—';
    if(remote&&['idle','loading'].includes(stockSummaryState.status))$('budget-stock-value-note').textContent=tr('Lecture TigerSystem en cours, indépendamment du chargement du Budget.','Loading TigerSystem separately from Budget data.');
    else if(remote){const reason=stockSummaryState.error?` ${stockSummaryState.error}`:'';$('budget-stock-value-note').textContent=`${tr('Valorisation TigerSystem indisponible; les factures et dépenses restent affichées.','TigerSystem valuation is unavailable; invoices and expenses remain visible.')}${reason}`;}
    else $('budget-stock-value-note').textContent=tr('Stock de filaments indisponible.','Filament stock is unavailable.');
    return;
  }
  const missing=Number(stock.unpriced_spool_count||0);
  $('budget-stock-value').textContent=missing&&!Number(stock.estimated_value_eur)?'—':money(stock.estimated_value_eur,'EUR');
  const basis=remote?tr('Prix produit HT TigerSystem au prorata du poids restant.','TigerSystem product price excl. VAT, prorated by remaining weight.'):tr('Coût d’achat enregistré, au prorata du poids restant.','Recorded purchase cost, prorated by remaining weight.');
  const updated=remote&&stockSummaryState.updatedAt?` ${tr('Mis à jour à','Updated at')} ${new Date(stockSummaryState.updatedAt).toLocaleTimeString(locale(),{hour:'2-digit',minute:'2-digit'})}.`:'';
  $('budget-stock-value-note').textContent=`${missing?`${basis} ${tr(`Partielle : prix absent pour ${missing} bobine(s).`,`Partial: price missing for ${missing} spool(s).`)}`:basis}${updated}`;
}
function renderMachines(){
  const host=$('budget-machines');host.replaceChildren();
  const machines=budget.machines||[];
  if(!machines.length){const empty=document.createElement('p');empty.className='budget-machine-empty';empty.textContent=tr('Aucune machine configurée.','No printers configured.');host.append(empty);}
  for(const machine of machines){
    const row=document.createElement('div');row.className='budget-machine-row';
    const name=document.createElement('span');name.textContent=machine.name;
    const price=document.createElement('b');price.textContent=money(machine.purchase_eur,'EUR');
    row.append(name,price);host.append(row);
  }
  $('budget-machine-total').textContent=money(budget.machine_purchase_total_eur,'EUR');
}
function renderInvoices(){
  const host=$('budget-invoices');host.replaceChildren();
  if(!budget.invoices?.length)emptyRow(host,6,tr('Aucune facture trouvée.','No invoices found.'));
  for(const item of budget.invoices||[]){
    const status=invoiceStatus(item),labels={paid:tr('Payée','Paid'),unpaid:tr('En attente','Pending'),overdue:tr('En retard','Overdue'),cancelled:tr('Annulée','Cancelled')};
    const row=document.createElement('tr');
    for(const value of [item.number,item.client||'—',dateText(item.due_date),labels[status]||status,money(item.amount_ht,item.currency),money(item.vat,item.currency)]){const cell=document.createElement('td');cell.textContent=value;cell.className='budget-invoice-amount';row.append(cell);}
    host.append(row);
  }
  $('invoice-count').textContent=tr(`${budget.invoice_count||0} facture(s) · page ${budget.invoice_page} sur ${budget.invoice_pages}.`,`${budget.invoice_count||0} invoice(s) · page ${budget.invoice_page} of ${budget.invoice_pages}.`);
  $('invoice-page-label').textContent=tr(`Page ${budget.invoice_page} / ${budget.invoice_pages}`,`Page ${budget.invoice_page} / ${budget.invoice_pages}`);
  $('invoice-prev').disabled=budget.invoice_page<=1;$('invoice-next').disabled=budget.invoice_page>=budget.invoice_pages;
}
function renderPurchases(){
  const host=$('budget-purchases');host.replaceChildren();
  if(!budget.purchases?.length)emptyRow(host,6,tr('Aucun achat trouvé.','No purchases found.'));
  for(const item of budget.purchases||[]){
    const row=document.createElement('tr'),description=item.item_label||item.details||item.item_type;
    for(const value of [dateText(item.date,true),description,`${item.quantity} ${item.unit}`,item.reference||'—',item.actor||'—',money(item.cost_eur,'EUR')]){const cell=document.createElement('td');cell.textContent=value;row.append(cell);}
    host.append(row);
  }
  $('purchase-count').textContent=tr(`${budget.purchase_count||0} achat(s) · page ${budget.purchase_page} sur ${budget.purchase_pages}.`,`${budget.purchase_count||0} purchase(s) · page ${budget.purchase_page} of ${budget.purchase_pages}.`);
  $('purchase-page-label').textContent=`${tr('Page','Page')} ${budget.purchase_page} / ${budget.purchase_pages}`;
  $('purchase-prev').disabled=budget.purchase_page<=1;$('purchase-next').disabled=budget.purchase_page>=budget.purchase_pages;
}
function setPeriodDefaults(){
  const now=window.radisNow?window.radisNow():new Date(),zone=window.radisTimeZone||'Europe/Brussels';
  const year=new Intl.DateTimeFormat('en',{timeZone:zone,year:'numeric'}).format(now);
  $('budget-period-start').value=`${year}-01`;$('budget-period-end').value=`${year}-12`;
}
async function loadBudgetStockSummary(force=false){
  if(budget.stock_source!=='tigersystem'||stockSummaryRequest||(stockSummaryLoaded&&!force))return stockSummaryRequest;
  const source=budget.stock_source,requestId=++stockSummaryRequestId;
  stockSummaryState={source,summary:stockSummaryState.source===source?stockSummaryState.summary:null,error:'',status:'loading',updatedAt:null};renderMetrics();
  const request=(async()=>{
    try{
      const response=await fetch('/api/budget/stock-summary'),result=await response.json();
      if(!response.ok)throw new Error(result.detail||'TigerSystem stock summary unavailable.');
      if(requestId!==stockSummaryRequestId||budget.stock_source!==source)return;
      if(result.stock_source!==source){
        if(!['local','tigersystem'].includes(result.stock_source))throw new Error('Stock source changed to an unsupported value.');
        budget.stock_source=result.stock_source;
        stockSummaryState={source:result.stock_source,summary:result.stock_summary||null,error:result.stock_summary_error||'',status:result.stock_summary_status||'ready',updatedAt:result.stock_summary_updated_at||null};
        stockSummaryLoaded=true;
        return;
      }
      stockSummaryState={source,summary:result.stock_summary||null,error:result.stock_summary_error||'',status:result.stock_summary_status||'ready',updatedAt:result.stock_summary_updated_at||null};
    }catch(error){
      if(requestId!==stockSummaryRequestId||budget.stock_source!==source)return;
      stockSummaryState={source,summary:null,error:error.message,status:'error',updatedAt:null};
    }finally{
      if(requestId===stockSummaryRequestId){if(budget.stock_source===source)stockSummaryLoaded=true;renderMetrics();}
    }
  })();
  stockSummaryRequest=request;
  try{await request;}finally{if(requestId===stockSummaryRequestId)stockSummaryRequest=null;}
}
async function loadBudget(forceStockSummary=false){
  const status=$('budget-status'),sequence=++requestNumber;status.classList.add('hidden');
  const params=new URLSearchParams({invoice_page:String(budget.invoice_page||1),invoice_search:$('invoice-search').value,invoice_status:$('invoice-status').value,purchase_page:String(budget.purchase_page||1),purchase_search:$('purchase-search').value,period_start:$('budget-period-start').value,period_end:$('budget-period-end').value});
  try{
    const response=await fetch(`/api/budget?${params}`),result=await response.json();if(!response.ok)throw new Error(result.detail||'Budget unavailable.');if(sequence!==requestNumber)return;
    const previousSource=budget.stock_source;budget={...budget,...result};
    if(previousSource!==budget.stock_source||stockSummaryState.source!==budget.stock_source){
      stockSummaryRequestId++;stockSummaryRequest=null;stockSummaryLoaded=budget.stock_source!=='tigersystem';
      stockSummaryState={source:budget.stock_source,summary:budget.stock_source==='local'?result.stock_summary:null,error:'',status:budget.stock_source==='local'?'ready':'idle',updatedAt:null};
    }else if(budget.stock_source==='local')stockSummaryState={source:'local',summary:result.stock_summary,error:'',status:'ready',updatedAt:null};
    translateBudget();fillCurrencySelect();renderMetrics();renderMachines();renderCharts();renderInvoices();renderPurchases();
    if(budget.stock_source==='tigersystem')void loadBudgetStockSummary(forceStockSummary);
  }catch(error){if(sequence!==requestNumber)return;status.textContent=error.message;status.classList.remove('hidden');}
}
function queueSearch(){clearTimeout(searchTimer);searchTimer=setTimeout(()=>{budget.invoice_page=1;budget.purchase_page=1;loadBudget();},300);}
document.addEventListener('DOMContentLoaded',async()=>{
  await window.radisAuthReady;setPeriodDefaults();translateBudget();
  $('budget-refresh').onclick=()=>loadBudget(true);$('invoice-search').addEventListener('input',queueSearch);$('purchase-search').addEventListener('input',queueSearch);
  $('invoice-status').addEventListener('change',()=>{budget.invoice_page=1;loadBudget();});$('budget-chart-currency').addEventListener('change',renderCharts);
  $('budget-period-apply').onclick=()=>{const start=$('budget-period-start').value,end=$('budget-period-end').value;if(!start||!end||start>end){$('budget-period-status').textContent=tr('Vérifiez les mois de début et de fin.','Check the start and end months.');return;}$('budget-period-status').textContent='';budget.invoice_page=1;budget.purchase_page=1;loadBudget();};
  $('invoice-prev').onclick=()=>{budget.invoice_page=Math.max(1,budget.invoice_page-1);loadBudget();};$('invoice-next').onclick=()=>{budget.invoice_page+=1;loadBudget();};
  $('purchase-prev').onclick=()=>{budget.purchase_page=Math.max(1,budget.purchase_page-1);loadBudget();};$('purchase-next').onclick=()=>{budget.purchase_page+=1;loadBudget();};
  await loadBudget();
});
