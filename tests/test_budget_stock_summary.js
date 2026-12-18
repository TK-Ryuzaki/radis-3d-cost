const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');

const budgetSource=fs.readFileSync('app/static/budget.js','utf8');

function makeDocument(){
  const elements=new Map();
  return {
    elements,
    getElementById(id){
      if(!elements.has(id))elements.set(id,{value:'',textContent:'',classList:{add(){},remove(){}}});
      return elements.get(id);
    },
    addEventListener(){}
  };
}

function fakeBudgetResponse(page){
  return {
    stock_source:'tigersystem',stock_summary:null,stock_summary_status:'pending',
    invoice_page:page,invoice_pages:3,invoice_count:60,invoices:[],invoice_totals:{EUR:{paid:4,pending:7,cancelled:0,vat:1.47}},
    purchases:[],purchase_page:1,purchase_pages:1,purchase_count:0,expense_total_eur:0,
    machines:[],machine_purchase_total_eur:0,monthly:{months:[],expenses_eur:[],invoices:{}},
    language:'fr',currency:'EUR'
  };
}

test('slow TigerSystem valuation does not block Budget pagination or period changes',async()=>{
  const document=makeDocument();
  let financeCalls=0,summaryCalls=0,resolveSummary;
  const financeParams=[];
  const slowSummary=new Promise(resolve=>{resolveSummary=resolve;});
  const response=data=>({ok:true,json:async()=>data});
  const context={document,URLSearchParams,fetch:async url=>{
    if(String(url).startsWith('/api/budget?')){
      financeCalls++;
      const params=new URLSearchParams(String(url).split('?')[1]);
      financeParams.push(params);
      return response(fakeBudgetResponse(Number(params.get('invoice_page'))));
    }
    if(url==='/api/budget/stock-summary'){
      summaryCalls++;
      return slowSummary;
    }
    throw new Error(`Unexpected request: ${url}`);
  }};
  vm.runInNewContext(`${budgetSource}\ntranslateBudget=()=>{};fillCurrencySelect=()=>{};renderMachines=()=>{};renderCharts=()=>{};renderInvoices=()=>{};renderPurchases=()=>{};globalThis.testHooks={loadBudget,getPage:()=>budget.invoice_page,setPage:page=>budget.invoice_page=page,setPeriod:(start,end)=>{$('budget-period-start').value=start;$('budget-period-end').value=end;},getPendingSummary:()=>stockSummaryRequest,getStockValue:()=>$('budget-stock-value').textContent,getStockNote:()=>$('budget-stock-value-note').textContent,getPendingTotal:()=>budget.invoice_totals.EUR.pending,getStatus:()=>$('budget-status').textContent};`,context);

  await context.testHooks.loadBudget();
  assert.equal(financeCalls,1);
  assert.equal(summaryCalls,1);
  assert.equal(context.testHooks.getStockNote(),'Lecture TigerSystem en cours, indépendamment du chargement du Budget.');

  context.testHooks.setPage(2);
  await context.testHooks.loadBudget();
  assert.equal(context.testHooks.getPage(),2);
  assert.equal(financeCalls,2);
  assert.equal(summaryCalls,1);

  context.testHooks.setPage(1);
  context.testHooks.setPeriod('2026-02','2026-03');
  await context.testHooks.loadBudget();
  assert.equal(context.testHooks.getPage(),1);
  assert.equal(financeCalls,3);
  assert.equal(summaryCalls,1);
  assert.equal(financeParams[2].get('period_start'),'2026-02');

  const pendingStockRequest=context.testHooks.getPendingSummary();
  assert.ok(pendingStockRequest);
  setTimeout(()=>resolveSummary(response({
    stock_source:'tigersystem',stock_summary:null,stock_summary_error:'Tiger indisponible',
    stock_summary_status:'error',stock_summary_updated_at:'2026-12-05T12:00:00+00:00'
  })),650);
  await pendingStockRequest;
  assert.equal(context.testHooks.getStockValue(),'—');
  assert.match(context.testHooks.getStockNote(),/factures et dépenses restent affichées/);
  assert.match(context.testHooks.getStockNote(),/Tiger indisponible/);
  assert.equal(context.testHooks.getPendingTotal(),7);
  assert.equal(context.testHooks.getStatus(),'');
});

test('valuation response reconciles a stock-source change that happened while loading',async()=>{
  const document=makeDocument();
  let resolveSummary;
  const delayedSummary=new Promise(resolve=>{resolveSummary=resolve;});
  const response=data=>({ok:true,json:async()=>data});
  const context={document,URLSearchParams,fetch:async url=>{
    if(String(url).startsWith('/api/budget?'))return response(fakeBudgetResponse(1));
    if(url==='/api/budget/stock-summary')return delayedSummary;
    throw new Error(`Unexpected request: ${url}`);
  }};
  vm.runInNewContext(`${budgetSource}\ntranslateBudget=()=>{};fillCurrencySelect=()=>{};renderMachines=()=>{};renderCharts=()=>{};renderInvoices=()=>{};renderPurchases=()=>{};globalThis.testHooks={loadBudget,getSource:()=>budget.stock_source,getPendingSummary:()=>stockSummaryRequest,getStockValue:()=>$('budget-stock-value').textContent,getStockLabel:()=>$('budget-stock-value-label').textContent,getStockNote:()=>$('budget-stock-value-note').textContent};`,context);

  await context.testHooks.loadBudget();
  const pendingStockRequest=context.testHooks.getPendingSummary();
  assert.ok(pendingStockRequest);
  resolveSummary(response({
    stock_source:'local',
    stock_summary:{spool_count:1,remaining_weight_g:1000,estimated_value_eur:24,unpriced_spool_count:0,value_complete:true},
    stock_summary_error:'',stock_summary_status:'ready',stock_summary_updated_at:'2026-12-05T12:00:00+00:00'
  }));
  await pendingStockRequest;

  assert.equal(context.testHooks.getSource(),'local');
  assert.notEqual(context.testHooks.getStockValue(),'—');
  assert.equal(context.testHooks.getStockLabel(),'Valeur estimée du stock filament');
  assert.match(context.testHooks.getStockNote(),/Coût d’achat enregistré/);
  assert.doesNotMatch(context.testHooks.getStockNote(),/Lecture TigerSystem en cours/);
});

test('small remaining filament weights are shown in grams, and empty stock stays zero',()=>{
  const stockSource=fs.readFileSync('app/static/stock.js','utf8');
  const context={document:{addEventListener(){}}};
  vm.runInNewContext(`${stockSource}\nglobalThis.testFormatWeight=formatRemainingWeight;`,context);
  assert.equal(context.testFormatWeight(0.5),'0,5 g');
  assert.equal(context.testFormatWeight(0.004),'0,004 g');
  assert.equal(context.testFormatWeight(0),'0 g');
  assert.equal(context.testFormatWeight(10),'0,01 kg');
});
