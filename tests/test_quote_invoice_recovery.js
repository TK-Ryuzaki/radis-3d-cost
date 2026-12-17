const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const appScript = fs.readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this._text = '';
    this.value = '';
    this.disabled = false;
    this.checked = false;
    this.dataset = {};
    this.classList = {add() {}, remove() {}, toggle() {}};
    this.options = [];
  }
  get textContent() { return this._text + this.children.map(child => child?.textContent || '').join(''); }
  set textContent(value) { this._text = String(value ?? ''); this.children = []; }
  get selectedOptions() { return this.options.filter(option => option.value === this.value); }
  append(...children) { this.children.push(...children); for (const child of children) {if (child?.tagName === 'OPTION') this.options.push(child);if(child&&typeof child==='object')child.parent=this;} }
  replaceChildren(...children) { this._text = ''; this.children = [...children]; this.options = children.filter(child => child?.tagName === 'OPTION');for(const child of children)if(child&&typeof child==='object')child.parent=this; }
  querySelector(selector) { return selector === 'option[data-saved-vat]' ? this.options.find(option => option.dataset.savedVat) || null : null; }
  remove() { if (this.parent?.options) this.parent.options = this.parent.options.filter(option => option !== this);if(this.parent?.children)this.parent.children=this.parent.children.filter(child=>child!==this); }
  close() { this.closed = true; }
}

function makeApp(fetchImpl = async () => { throw new Error('Unexpected request'); }) {
  const elements = new Map();
  const getElement = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const document = {
    addEventListener() {},
    getElementById: getElement,
    querySelectorAll: () => [],
    createElement: tag => new Element(tag),
    createTextNode: text => ({textContent: String(text)}),
  };
  const context = {
    document,
    window: {confirm: () => true},
    fetch: fetchImpl,
    console,
    setTimeout,
    clearTimeout,
    Date,
    JSON,
    Math,
    Number,
    String,
    Array,
    Object,
    Promise,
    Error,
    TypeError,
    encodeURIComponent,
    Intl,
  };
  vm.createContext(context);
  vm.runInContext(appScript, context, {filename: 'app.js'});
  return {context, elements, getElement};
}

test('editing a quote keeps its saved 21% VAT when the default becomes 20% or 0%', () => {
  const {context, getElement} = makeApp();
  const select = getElement('vat');
  const defaultOption = new Element('option'); defaultOption.value = 'default'; select.append(defaultOption);
  const zeroOption = new Element('option'); zeroOption.value = 'zero'; select.append(zeroOption);

  for (const defaultVat of [21, 20, 0]) {
    vm.runInContext(`data={app_settings:{default_vat:${defaultVat},vat_regime:'standard',language:'fr'}}; setVatFromSavedQuote({vat_choice:'default',vat_rate:0.21});`, context);
    assert.equal(vm.runInContext('selectedVatRate()', context), 0.21);
    assert.equal(select.value, 'saved');

    select.value = 'default'; // The user explicitly chooses the new default.
    assert.equal(vm.runInContext('selectedVatRate()', context), defaultVat / 100);
  }
});

test('an untouched quote edit keeps its saved currency and exchange rate until pricing is changed', () => {
  const {context} = makeApp();
  vm.runInContext(`data={app_settings:{currency:'USD',language:'fr'},currency_rates:{rates:{USD:1.17}}};
    editingQuoteId='quote-old'; editingQuoteSnapshot={currency:'EUR',exchange_rate:1,inputs:{},calculation:{}}; quotePricingChanged=false;`, context);
  assert.equal(vm.runInContext('currencyCode()', context), 'EUR');
  assert.equal(vm.runInContext('fxRate()', context), 1);
  assert.equal(vm.runInContext('preserveQuoteCalculation()', context), true);

  vm.runInContext('quotePricingChanged=true', context);
  assert.equal(vm.runInContext('currencyCode()', context), 'USD');
  assert.equal(vm.runInContext('fxRate()', context), 1.17);
  assert.equal(vm.runInContext('preserveQuoteCalculation()', context), false);
});

test('an untouched TigerSystem quote edit skips fresh stock selection validation', () => {
  const {context} = makeApp();
  vm.runInContext("editingQuoteId='quote-tiger'; quotePricingChanged=false", context);
  assert.equal(vm.runInContext('shouldValidateStockSelections()', context), false);
  vm.runInContext('quotePricingChanged=true', context);
  assert.equal(vm.runInContext('shouldValidateStockSelections()', context), true);
});

test('calculating an untouched edited quote shows its saved amount and does not request current pricing', async () => {
  const requests = [];
  const {context, getElement} = makeApp(async (...args) => { requests.push(args); throw new Error('Unexpected recalculation'); });
  vm.runInContext(`data={app_settings:{currency:'USD',language:'fr',custom_fee_templates:[]},
    currency_rates:{rates:{USD:1.17}},machines:{Printer:{}},electricity:{status:'ok',rates:{Wallonie:0.3},period:'current'}};
    editingQuoteId='quote-old'; quotePricingChanged=false;
    editingQuoteSnapshot={currency:'EUR',exchange_rate:1,
      inputs:{machine_name:'Printer',machine:{},quantity:1,hours:1,minutes:0,labor_minutes:10,labor_eur_h:12,
        electricity_rate:0.2,region:'Wallonie',materials:[],other_fees:[],failure_rate:0,markup_rate:0,
        vat_rate:0.21,vat_choice:'default',currency:'EUR',exchange_rate:1},
      calculation:{material_grams:0,material:0,electricity:0.01,depreciation:0.1,maintenance:0.5,
        labor:2,other:0,failure:0,total:2.61,cost_each:10.92,sale_ht_each:10.92,sale_ht_total:10.92,
        sale_vat_total:2.29,sale_ttc_each:13.21,sale_ttc_total:13.21}};`, context);

  await context.calculateNow();

  assert.equal(requests.length, 0);
  assert.match(getElement('sale-ht-total').textContent, /10,92/);
  assert.equal(getElement('rate-note').textContent.includes('EUR/kWh'), true);
});

test('email queue failure leaves the issued invoice visible and retry sends only the email', async () => {
  const calls = [];
  const events = [];
  let emailAttempts = 0;
  let dialog;
  let status;
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, method: options.method || 'GET'});
    if (url === '/api/quotes/quote-test/invoice') {
      events.push('create');
      return {ok: true, status: 200, json: async () => ({
        id: 'invoice-test', invoice_number: 'RADIS-F-TEST-0001',
        pdf_url: '/api/invoices/invoice-test.pdf', already_exists: true,
      })};
    }
    if (url === '/api/invoices/invoice-test/email') {
      events.push('email');
      assert.equal(dialog.closed, true);
      assert.match(status.textContent, /RADIS-F-TEST-0001/);
      assert.equal(status.children.find(child => child.tagName === 'A')?.href, '/api/invoices/invoice-test.pdf');
      emailAttempts += 1;
      if (emailAttempts === 1) return {ok: false, status: 503, json: async () => ({detail: 'Redis temporarily unavailable.'})};
      return {ok: true, status: 202, json: async () => ({delivery_id: 'delivery-test'})};
    }
    throw new Error(`Unexpected request: ${url}`);
  };
  const {context, getElement} = makeApp(fetchImpl);
  context.loadInvoices = async () => { events.push('invoice-list'); };
  context.loadAvailableQuotes = async () => { events.push('quotes-list'); status.textContent = 'Available quote list temporarily unavailable.'; };
  context.waitForEmailDelivery = async () => ({status: 'sent', message: 'E-mail envoyé.'});
  vm.runInContext("data={app_settings:{language:'fr'}}; quoteToInvoice={id:'quote-test'};", context);

  getElement('invoice-create');
  getElement('invoice-customer-name').value = 'Client fictif';
  getElement('invoice-customer-email').value = 'client@example.test';
  getElement('invoice-customer-vat').value = '';
  getElement('invoice-customer-address').value = 'Adresse fictive';
  getElement('invoice-due-date').value = '2026-12-31';
  getElement('invoice-tax-treatment').value = '';
  getElement('invoice-vat-mention-custom').value = '';
  getElement('invoice-email-after').checked = true;
  dialog = getElement('invoice-dialog');
  status = getElement('invoice-status-message');

  await context.submitInvoice({preventDefault() {}});

  assert.equal(dialog.closed, true);
  assert.deepEqual(events, ['create', 'invoice-list', 'quotes-list', 'email']);
  assert.match(status.textContent, /RADIS-F-TEST-0001/);
  assert.equal(status.children.find(child => child.tagName === 'A')?.href, '/api/invoices/invoice-test.pdf');
  const retry = status.children.find(child => child.tagName === 'BUTTON');
  assert.equal(retry?.textContent, 'Relancer l’e-mail');

  await retry.onclick();
  assert.equal(calls.filter(call => call.url === '/api/quotes/quote-test/invoice').length, 1);
  assert.equal(emailAttempts, 2);
  assert.match(status.textContent, /RADIS-F-TEST-0001/);
  assert.equal(status.children.find(child => child.tagName === 'A')?.href, '/api/invoices/invoice-test.pdf');
  assert.match(status.textContent, /E-mail envoyé/);
});
