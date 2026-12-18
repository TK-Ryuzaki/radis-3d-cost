const $ = id => document.getElementById(id);
let settings = {catalog_sources: [], manual_tariffs: [], machines: {}, app_settings: {}};
let lastHealthCheck = null;
let settingsLoaded = false;
let backgroundJobRecords = [];
let backgroundJobTab = null;
let backgroundJobTabManual = false;
let catalogDiscoveryResult = null;
const backgroundJobPages = {finished: 1, running: 1, failed: 1};
const BACKGROUND_JOBS_PER_PAGE = 5;
const fx = () => Number(settings.currency_rates?.rates?.[$('currency')?.value || settings.app_settings.currency || 'EUR'] || 1);
function configureVatRegimeOptions(country, selected='standard') {
  const en=$('language')?.value==='en',select=$('vat-regime');
  if(!select)return;
  const options=[[en?'Standard VAT regime':'Régime normal de TVA','standard']];
  if(country==='BE')options.push([en?'Small-business VAT exemption (Belgium)':'Franchise des petites entreprises (Belgique)','be_small_business']);
  if(country==='FR')options.push([en?'VAT exemption scheme (France)':'Franchise en base de TVA (France)','fr_franchise_base']);
  select.replaceChildren(...options.map(([label,value])=>new Option(label,value)));
  select.value=options.some(([,value])=>value===selected)?selected:'standard';
  const note=$('vat-regime-note');
  if(note){
    const regime=select.value;
    const limitation=en
      ?'RADIS does not check thresholds, eligibility or cross-border rules; confirm the treatment for each transaction.'
      :'RADIS ne vérifie ni les seuils, ni l’éligibilité, ni les règles transfrontalières ; confirmez le traitement applicable à chaque opération.';
    note.textContent=regime==='be_small_business'
      ?(en?`New quotes use 0% and show the Belgian small-business exemption wording. ${limitation}`:`Les nouveaux devis utilisent 0 % et affichent la mention belge de franchise. ${limitation}`)
      :regime==='fr_franchise_base'
        ?(en?`New quotes use 0% and show the French exemption wording valid on the document date. ${limitation}`:`Les nouveaux devis utilisent 0 % et affichent la mention française valide à la date du document. ${limitation}`)
        :(en?`For a standard regime, choose the legal reason when issuing an invoice with 0% VAT. ${limitation}`:`En régime normal, choisissez le motif légal lors de l’émission d’une facture à 0 %. ${limitation}`);
  }
}
const currencyRateMessage = () => { const rate=settings.currency_rates?.rates?.[$('currency').value]; return rate?`1 EUR = ${Number(rate).toFixed(4)} ${$('currency').value} · ECB ${settings.currency_rates.period||''}`:($('language').value==='en'?'Exchange rate unavailable. Refresh ECB sources first.':'Taux indisponible. Actualisez les sources BCE avant de choisir cette devise.'); };
function localizedSettingsError(message, english=$('language')?.value==='en') {
  if(!english)return message;
  const translations={
    'Choisissez la Belgique, la France ou un autre pays pour le siège de l’entreprise.':'Choose Belgium, France or another country for the company headquarters.','Le régime belge de franchise doit être associé à une entreprise établie en Belgique.':'The Belgian exemption scheme must be used for a business established in Belgium.','La franchise en base française doit être associée à une entreprise établie en France.':'The French exemption scheme must be used for a business established in France.','Le régime de TVA sélectionné n’est pas pris en charge.':'The selected VAT regime is not supported.',
    'L’URL TigerStudio doit être une adresse HTTP ou HTTPS valide, sans identifiants.':'The TigerStudio URL must be a valid HTTP or HTTPS address without credentials.','L’option du bouton TigerStudio doit être une case à cocher valide.':'The TigerStudio button option must be a valid checkbox value.','Renseignez une URL valide avant d’afficher le bouton TigerStudio.':'Enter a valid URL before showing the TigerStudio button.','L’option d’ajout de TVA aux prix TigerSystem doit être une case à cocher valide.':'The option to add VAT to TigerSystem prices must be a valid checkbox value.','Le taux de TVA appliqué aux prix TigerSystem est invalide.':'The VAT rate applied to TigerSystem prices is invalid.','Le taux de TVA appliqué aux prix TigerSystem doit être compris entre 0 et 100 %.':'The VAT rate applied to TigerSystem prices must be between 0 and 100%.',
    'Impossible de charger les réglages.':'Could not load settings.','Enregistrement impossible.':'Could not save settings.',
    'Configurez l’adresse e-mail et le mot de passe TigerSystem avant de choisir cette source.':'Enter the TigerSystem email address and password before selecting this source.','L’adresse e-mail du compte TigerSystem est invalide.':'The TigerSystem account email address is invalid.','Enregistrez le mot de passe TigerSystem dans Paramètres > Sources et machines.':'Save the TigerSystem password in Settings > Catalogues and printers.','Renseignez l’adresse e-mail et le mot de passe du compte TigerSystem.':'Enter the TigerSystem account email and password.','Connexion TigerSystem refusée. Vérifiez l’adresse e-mail et le mot de passe.':'TigerSystem sign-in was refused. Check the email address and password.','TigerSystem a temporairement limité les connexions. Réessayez plus tard.':'TigerSystem temporarily limited sign-ins. Try again later.','TigerSystem refuse l’accès à cet inventaire. Vérifiez le compte et ses droits de lecture.':'TigerSystem refused access to this inventory. Check the account and its read permissions.','TigerSystem est injoignable. Vérifiez l’accès Internet du container.':'TigerSystem is unreachable. Check the container’s internet access.','La session TigerSystem a expiré; reconnectez le compte dans les paramètres.':'The TigerSystem session expired; reconnect the account in Settings.','TigerSystem limite temporairement les requêtes. Réessayez dans quelques instants.':'TigerSystem is temporarily rate limiting requests. Try again shortly.','Un service TigerSystem est temporairement indisponible.':'A TigerSystem service is temporarily unavailable.',
    'Contrôle des documents impossible.':'Could not check the saved documents.','Contrôle des documents impossible':'Could not check the saved documents.',
    'Mise à jour des documents impossible.':'Could not update the documents.','Impossible de suivre la tâche en arrière-plan.':'Could not follow the background task.',
    'Le test SMTP a échoué.':'The SMTP test failed.','Téléversement refusé.':'Upload rejected.',
    'Le fichier dépasse la limite de 5 Mo.':'The file exceeds the 5 MB limit.',
    'Saisissez une adresse e-mail valide pour recevoir le test.':'Enter a valid recipient email address.',
    'Enregistrez une adresse d’expéditeur valide dans les paramètres SMTP.':'Save a valid sender address in the SMTP settings.',
    'Téléversement impossible.':'Upload failed.','Formats acceptés : PNG, JPEG et WebP. Les fichiers SVG et GIF ne sont pas acceptés.':'Supported formats: PNG, JPEG and WebP. SVG and GIF files are not accepted.',
    'La facture de machine ne peut pas dépasser 10 Mo.':'A machine invoice cannot exceed 10 MB.','Le fichier PDF est invalide.':'The PDF file is invalid.',
    'Formats acceptés : PDF, JPEG, PNG ou WebP.':'Supported formats: PDF, JPEG, PNG or WebP.','La facture de machine est introuvable.':'Machine invoice not found.',
    'Vérifiez les machines, catalogues et tarifs configurés.':'Check the configured printers, catalogues and rates.',
    'L’option d’impression réseau doit être une case à cocher valide.':'The network printing option must be a valid checkbox value.','L’adresse IP de l’imprimante Brother est invalide.':'The Brother printer IP address is invalid.','Saisissez une adresse IPv4 privée pour l’imprimante Brother.':'Enter a private IPv4 address for the Brother printer.','L’imprimante doit utiliser une adresse IPv4 privée du réseau local.':'The printer must use a private IPv4 address on the local network.','Choisissez un modèle Brother QL-810W ou QL-820NWB.':'Choose a Brother QL-810W or QL-820NWB model.','Renseignez l’adresse IP privée de l’imprimante QR avant d’activer l’impression directe.':'Enter the QR printer private IP before enabling direct printing.','Renseignez l’adresse IP privée de l’imprimante descriptive avant d’activer l’impression directe.':'Enter the description printer private IP before enabling direct printing.','Choisissez une imprimante QR ronde ou descriptive.':'Choose a round QR or descriptive printer.','Service d’impression indisponible. Vérifiez que le service Brother est démarré dans Docker.':'Print service unavailable. Check that the Brother service is running in Docker.','Connexion à l’imprimante impossible sur le port TCP 9100.':'Could not connect to the printer on TCP port 9100.','L’imprimante n’a pas accepté l’étiquette.':'The printer did not accept the label.',
    'Choisissez la devise utilisée par les prix de ce catalogue.':'Choose the currency used by this catalogue’s prices.',
    'Ajoutez au moins une machine.':'Add at least one printer.','Devise non prise en charge.':'Currency is not supported.',
    'Aucun taux BCE disponible pour cette devise. Actualisez d’abord les sources.':'No ECB rate is available for this currency. Refresh the sources first.',
    'Langue non prise en charge.':'Language is not supported.','Le fuseau horaire ne peut dépasser 80 caractères.':'The time zone cannot exceed 80 characters.',
    'Fuseau horaire invalide; utilisez un identifiant IANA tel que Europe/Brussels ou UTC.':'Invalid time zone; use an IANA identifier such as Europe/Brussels or UTC.',
    'Le délai de paiement doit être compris entre 0 et 365 jours.':'Payment terms must be between 0 and 365 days.',
    'L’adresse e-mail de contact est invalide.':'The contact email address is invalid.','Le numéro de téléphone de contact est invalide.':'The contact phone number is invalid.',
    'Le domaine public doit être une origine HTTPS sans chemin, identifiants, paramètres ou fragment.':'The public domain must be an HTTPS origin without a path, credentials, query or fragment.',
    'L’IBAN doit être complet et valide (contrôle IBAN incorrect).':'The IBAN is incomplete or invalid (IBAN checksum failed).',
    'La TVA par défaut doit être comprise entre 0 et 100 %.':'Default VAT must be between 0 and 100%.',
    'La description d’un frais prédéfini ne peut pas dépasser 500 caractères.':'A saved fee description cannot exceed 500 characters.',
    'Choisissez un tarif électrique disponible pour les nouveaux devis.':'Choose an available electricity tariff for new quotes.',
    'Le tarif électrique personnel doit être compris entre 0 et 1 000 000 EUR/kWh.':'The personal electricity rate must be between EUR 0 and 1,000,000 per kWh.',
    'Le taux d’échec par défaut doit être compris entre 0 et 99 %.':'The default failure rate must be between 0 and 99%.',
    'Le préfixe de devis doit contenir au plus 24 caractères (lettres, chiffres, tiret ou souligné).':'The quote prefix can contain up to 24 letters, numbers, hyphens or underscores.',
    'Le préfixe de facture doit contenir de 1 à 24 caractères (lettres, chiffres, tiret ou souligné).':'The invoice prefix must contain 1 to 24 letters, numbers, hyphens or underscores.',
    'Le fournisseur d’authentification doit être local, Authentik ou OIDC.':'The authentication provider must be Local, Authentik or OIDC.',
    'Ajoutez l’adresse ou le réseau du proxy Authentik avant d’activer ce mode.':'Add the Authentik proxy address or network before enabling this mode.',
    'Ajoutez au moins un réseau IP avant d’activer la restriction de l’administrateur local.':'Add at least one IP network before restricting local Admin access.',
    'Saisissez l’URL HTTPS du document OIDC well-known du fournisseur.':'Enter the provider’s HTTPS OIDC well-known URL.',
    'Saisissez le FQDN du répertoire utilisé par les claims OIDC, par exemple ldap.example.org.':'Enter the directory FQDN used in OIDC claims, for example ldap.example.org.',
    'Saisissez un Application ID OIDC valide.':'Enter a valid OIDC Application ID.',
    'Enregistrez le secret client OIDC avant d’activer ce fournisseur.':'Save the OIDC client secret before enabling this provider.',
    'L’URL Manyfold doit être une adresse HTTP ou HTTPS valide, sans identifiants.':'The Manyfold URL must be a valid HTTP or HTTPS address without credentials.',
    'Renseignez une URL valide avant d’afficher le bouton Manyfold.':'Enter a valid URL before showing the Manyfold button.',
    'L’option du bouton Manyfold doit être une case à cocher valide.':'The Manyfold button option must be a valid checkbox value.',
    'Vérifiez le port et le mode de sécurité SMTP.':'Check the SMTP port and security mode.',
    'Configurez un serveur SMTP et une adresse d’expéditeur valides pour activer le récapitulatif.':'Set a valid SMTP server and sender address to enable the digest.',
    'Vérifiez le port et la sécurité SMTP avant d’activer le récapitulatif.':'Check the SMTP port and security mode before enabling the digest.',
    'Une adresse e-mail de notification est invalide.':'A notification email address is invalid.',
    'Ajoutez au moins une adresse avant d’activer les e-mails de notification.':'Add at least one recipient before enabling notification emails.',
    'Configurez au maximum 20 adresses e-mail de notification.':'Configure up to 20 notification email addresses.',
    'La fréquence des notifications doit être quotidienne, hebdomadaire ou personnalisée.':'Choose daily, weekly or selected-day notifications.',
    'Sélectionnez au moins un jour pour le récapitulatif personnalisé.':'Select at least one day for the custom digest schedule.',
    'L’heure du récapitulatif doit être au format HH:MM.':'Enter the digest time in HH:MM format.',
    'L’adresse e-mail d’expédition est invalide.':'The sender email address is invalid.',
    'Vérifiez l’adresse e-mail et le PDF de la facture.':'Check the email address and invoice PDF.',
    'La file Redis est indisponible; migration non lancée.':'The Redis queue is unavailable; migration was not started.',
    'La tâche a échoué. Consultez les journaux du worker.':'The task failed. Check the worker logs.',
    'La tâche prend trop de temps. Elle continue en arrière-plan; consultez son état plus tard.':'The task is taking longer than expected. It continues in the background; check its status later.'
  };
  return translations[message]||window.radisTranslateAuthError?.(message,'en')||message;
}
const field = (label, value, type = 'text', step = '') => {
  const wrapper = document.createElement('label'); wrapper.textContent = label; if (type === 'checkbox') wrapper.className = 'checkbox-row';
  const input = document.createElement('input'); input.type = type; input.value = value ?? '';
  if (type === 'number') { input.min = '0'; input.step = step || '0.01'; }
  wrapper.append(input); return {wrapper, input};
};
const removeButton = row => { const button = document.createElement('button'); button.type = 'button'; button.className = 'button button-light remove-setting'; button.textContent = 'Supprimer'; button.onclick = () => row.remove(); return button; };

function renderCatalogs() {
  const host = $('catalog-list'); host.replaceChildren();
  for (const source of settings.catalog_sources) {
    const row = document.createElement('div'); row.className = 'settings-row catalog-row'; row.dataset.id = source.id || '';
    const name = field('Nom du catalogue', source.name); const url = field('URL du catalogue', source.url);
    name.input.classList.add('catalog-name');
    const region = field('Marché / région', source.region || ''); region.input.classList.add('catalog-region'); region.input.placeholder='Europe, Belgique, États-Unis…';
    const currency = document.createElement('label'); currency.textContent = 'Devise des prix';
    const currencySelect = document.createElement('select');
    for (const [value, label] of [['', 'Auto / À confirmer'], ['EUR', 'EUR (€)'], ['USD', 'USD ($)'], ['GBP', 'GBP (£)'], ['CHF', 'CHF'], ['CAD', 'CAD (CA$)'], ['AUD', 'AUD (AU$)'], ['JPY', 'JPY (¥)'], ['PLN', 'PLN (zł)']]) {
      const option = document.createElement('option'); option.value = value; option.textContent = label; currencySelect.append(option);
    }
    currencySelect.value = source.currency === '' ? '' : (source.currency || 'EUR'); currency.append(currencySelect);
    const enabled = field('Actif', '', 'checkbox'); enabled.input.checked = source.enabled !== false;
    enabled.input.classList.add('catalog-enabled');
    row.append(name.wrapper, url.wrapper, region.wrapper, currency, enabled.wrapper, removeButton(row)); host.append(row);
  }
}

function renderCatalogDiscoveryResults(result) {
  catalogDiscoveryResult = result;
  const host = $('catalog-discovery-results'); host.replaceChildren();
  const en = $('language').value === 'en';
  const candidates = Array.isArray(result?.candidates) ? result.candidates : [];
  if (!candidates.length) {
    const empty = document.createElement('p'); empty.className = 'field-note';
    empty.textContent = en ? 'No catalogues with priced filament references were found.' : 'Aucun catalogue contenant des références de filament tarifées n’a été trouvé.';
    host.append(empty);
  }
  for (const candidate of candidates) {
    const card = document.createElement('article'); card.className = 'catalog-discovery-result';
    const heading = document.createElement('h4');
    const itemLabel=String(candidate.label||'').split(' · ').slice(1).join(' · ');
    const kindLabel=candidate.kind==='product'?(en?'Product page':'Fiche produit'):(en?'Collection':'Collection');
    heading.textContent = `${candidate.name || 'Catalogue'} · ${kindLabel}${itemLabel?` · ${itemLabel}`:''}`;
    const url = document.createElement('code'); url.className = 'catalog-discovery-url'; url.textContent = candidate.url || '';
    const regionNames=en?{'Belgique':'Belgium','États-Unis':'United States','Royaume-Uni':'United Kingdom','Suisse':'Switzerland','Canada':'Canada','Australie':'Australia','Japon':'Japan','Pologne':'Poland','À confirmer':'To confirm'}:{};
    const market=regionNames[candidate.region]||candidate.region||(en?'market to confirm':'marché à confirmer');
    const details = document.createElement('p'); details.textContent = `${Number(candidate.references || 0)} ${en ? 'priced references' : 'références tarifées'} · ${candidate.currency ? `${candidate.currency} (${candidate.currency_symbol || candidate.currency})` : (en ? 'currency to confirm' : 'devise à confirmer')} · ${market}`;
    const add = document.createElement('button'); add.type = 'button'; add.className = 'button button-light'; add.textContent = en ? 'Add this source' : 'Ajouter cette source';
    add.onclick = () => {
      settings.catalog_sources = readRows('.catalog-row', 'catalog');
      const existing = settings.catalog_sources.find(source => source.url.replace(/\/$/, '').toLowerCase() === String(candidate.url || '').replace(/\/$/, '').toLowerCase());
      if (existing) {
        $('catalog-discovery-status').textContent = en ? 'This URL is already in the settings list.' : 'Cette URL figure déjà dans la liste des paramètres.';
        return;
      }
      settings.catalog_sources.push({id: crypto.randomUUID(), name: candidate.name || '', url: candidate.url || '', enabled: true, currency: candidate.currency || '', region: candidate.region || ''});
      renderCatalogs(); applyLocale($('language').value || 'fr');
      $('catalog-discovery-status').textContent = en ? 'Added to the settings form. Save the settings to use it.' : 'Ajouté au formulaire. Enregistrez les paramètres pour l’utiliser.';
    };
    card.append(heading, url, details, add); host.append(card);
  }
  const errors = Array.isArray(result?.errors) ? result.errors : [];
  for (const message of errors) {
    const error = document.createElement('p'); error.className = 'catalog-discovery-error'; error.textContent = message; host.append(error);
  }
}

async function discoverCatalogs() {
  const en = $('language').value === 'en', button = $('catalog-discovery-start');
  const query = $('catalog-discovery-query').value.trim();
  if (!query) { $('catalog-discovery-status').textContent = en ? 'Enter a brand or public HTTPS URL.' : 'Saisissez une marque ou une URL HTTPS publique.'; return; }
  catalogDiscoveryResult = null;
  button.disabled = true; $('catalog-discovery-results').replaceChildren();
  $('catalog-discovery-status').textContent = en ? 'Searching in the worker…' : 'Recherche en cours dans le worker…';
  try {
    const response = await fetch('/api/catalogs/discover', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({query})});
    const queued = await response.json();
    if (!response.ok) throw new Error(queued.detail || (en ? 'Could not start the search.' : 'Impossible de lancer la recherche.'));
    let result = null;
    for (let attempt = 0; attempt < 900; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      const statusResponse = await fetch(`/api/jobs/${encodeURIComponent(queued.job_id)}`);
      const job = await statusResponse.json();
      if (!statusResponse.ok) throw new Error(job.detail || (en ? 'Could not read the search status.' : 'Impossible de lire l’état de la recherche.'));
      if (job.status === 'finished') { result = job.result; break; }
      if (['failed','stopped','canceled'].includes(job.status)) throw new Error(job.error || (en ? 'The search task failed.' : 'La recherche a échoué.'));
      $('catalog-discovery-status').textContent = en ? `Searching… ${job.status}` : `Recherche… ${job.status}`;
    }
    if (!result) throw new Error(en ? 'The search is still running. Check Background tasks in System settings.' : 'La recherche continue. Consultez les tâches en arrière-plan dans les paramètres Système.');
    renderCatalogDiscoveryResults(result);
    $('catalog-discovery-status').textContent = result.rate_limited
      ? (en ? `The shop limited requests. Retry from System settings after at least ${Number(result.retry_after_seconds || 0)} seconds.` : `La boutique a limité les requêtes. Relancez la tâche depuis Système après au moins ${Number(result.retry_after_seconds || 0)} secondes.`)
      : (en ? `${Number(result.candidate_count || 0)} catalogue candidate(s) found.` : `${Number(result.candidate_count || 0)} catalogue(s) proposé(s).`);
  } catch (error) {
    $('catalog-discovery-status').textContent = error.message;
  } finally { button.disabled = false; }
}
function renderTariffs() {
  const host = $('tariff-list'); host.replaceChildren();
  for (const tariff of settings.manual_tariffs) {
    const row = document.createElement('div'); row.className = 'settings-row tariff-row'; row.dataset.id = tariff.id || '';
    row.append(field('Pays', tariff.country).wrapper, field('Région', tariff.region).wrapper, field(`Prix ${$('currency')?.value || 'EUR'}/kWh`, Number(tariff.price_eur_kwh||0)*fx(), 'number', '0.001').wrapper, removeButton(row)); host.append(row);
  }
  renderElectricityDefault();
}
function renderElectricityDefault() {
  const select = $('electricity-default-region');
  if (!select) return;
  const configured = settings.app_settings?.electricity_default_region || '';
  const selected = select.value || configured;
  const english = $('language')?.value === 'en';
  const regionLabels = english ? {Wallonie:'Wallonia', Belgique:'Belgium', Flandre:'Flanders', Bruxelles:'Brussels'} : {};
  select.replaceChildren();
  const rates = settings.electricity?.rates || {};
  for (const name of Object.keys(rates).filter(key => Number.isFinite(Number(rates[key])) && Number(rates[key]) >= 0)) {
    select.add(new Option(regionLabels[name] || name, name));
  }
  for (const tariff of settings.manual_tariffs || []) {
    select.add(new Option(`${tariff.country} — ${tariff.region}`, `tariff:${tariff.id}`));
  }
  select.add(new Option(english ? 'Personal' : 'Personnel', 'Personnel'));
  const choices = [...select.options].map(option => option.value);
  select.value = choices.includes(selected) ? selected : choices[0] || 'Personnel';
}
function readDefaultFeeTemplates(rate=fx()) {
  return [...document.querySelectorAll('.default-fee-row')].map(row => ({
    name:row.querySelector('.default-fee-name').value.trim(),
    description:row.querySelector('.default-fee-description').value.trim(),
    price_eur:Number(row.querySelector('.default-fee-price').value||0)/rate
  }));
}
function renderDefaultFees(rows=settings.app_settings.custom_fee_templates||[]) {
  const host=$('default-fee-list');host.replaceChildren();
  const en=$('language').value==='en',currency=$('currency').value||'EUR';
  for(const fee of rows){
    const row=document.createElement('div');row.className='settings-row default-fee-row';
    const name=field(en?'Fee name':'Nom du frais',fee.name||'');name.input.className='default-fee-name';name.input.maxLength=200;
    const description=field(en?'Description':'Description',fee.description||'');description.input.className='default-fee-description';description.input.maxLength=500;description.input.placeholder=en?'Printed on the quote and invoice':'Affichée sur le devis et la facture';
    const price=field(`${en?'Price':'Prix'} (${currency})`,Number(fee.price_eur||0)*fx(),'number','0.01');price.input.className='default-fee-price';
    row.append(name.wrapper,description.wrapper,price.wrapper,removeButton(row));host.append(row);
  }
}
function renderMachines() {
  const host = $('machine-list'); host.replaceChildren();
  for (const [name, machine] of Object.entries(settings.machines)) {
    const row = document.createElement('div'); row.className = 'settings-row machine-row'; row.dataset.name = name;
    const nameField = field('Nom', name); nameField.input.dataset.machineField = 'name';
    const powerField = field('Puissance moyenne (W)', machine.power_w, 'number', '1'); powerField.input.dataset.machineField = 'power_w';
    const purchaseField = field(`Prix achat (${$('currency')?.value || 'EUR'})`, Number(machine.purchase_eur||0)*fx(), 'number', '1'); purchaseField.input.dataset.machineField = 'purchase_eur';
    const lifeField = field('Durée de vie (h)', machine.life_hours, 'number', '100'); lifeField.input.dataset.machineField = 'life_hours';
    const maintenanceField = field(`Entretien (${$('currency')?.value || 'EUR'}/h)`, Number(machine.maintenance_eur_h||0)*fx(), 'number', '0.01'); maintenanceField.input.dataset.machineField = 'maintenance_eur_h';
    const serial = field('N° de série', machine.serial_number || '');
    serial.input.dataset.machineField = 'serial_number';
    const invoice = document.createElement('div'); invoice.className = 'machine-invoice-setting';
    const invoiceLabel = document.createElement('label'); invoiceLabel.textContent = 'Facture d’achat';
    const invoiceInput = document.createElement('input'); invoiceInput.type = 'file'; invoiceInput.accept = 'application/pdf,image/jpeg,image/png,image/webp';
    invoiceInput.addEventListener('change', async () => {
      const file = invoiceInput.files?.[0]; if (!file) return;
      if (file.size > 10*1024*1024) { invoiceLabel.append(document.createTextNode(' · 10 Mo maximum')); invoiceInput.value=''; return; }
      const form = new FormData(); form.append('machine', row.dataset.name); form.append('file', file);
      try {
        const response = await fetch('/api/settings/machine-invoice', {method:'POST',body:form}); const result=await response.json();
        if(!response.ok)throw new Error(localizedSettingsError(result.detail||'Téléversement impossible.',en));
        settings.machines[name] = {...settings.machines[name], invoice_storage_key:result.storage_key, invoice_original_name:result.filename, invoice_url:result.url};
        let link=invoice.querySelector('a'); if(!link){link=document.createElement('a');invoice.append(link);} link.href=result.url;link.textContent=result.filename;link.target='_blank';link.rel='noopener';
      } catch(error) { invoiceLabel.append(document.createTextNode(` · ${localizedSettingsError(error.message,$('language').value==='en')}`)); }
      finally { invoiceInput.value=''; }
    });
    invoice.append(invoiceLabel,invoiceInput);
    if(machine.invoice_url){const link=document.createElement('a');link.href=machine.invoice_url;link.textContent=machine.invoice_original_name||'Voir la facture';link.target='_blank';link.rel='noopener';invoice.append(link);}
    row.append(nameField.wrapper, powerField.wrapper, purchaseField.wrapper, lifeField.wrapper,
      maintenanceField.wrapper, serial.wrapper, invoice, removeButton(row)); host.append(row);
  }
}
function readRows(selector, type) {
  return [...document.querySelectorAll(selector)].map(row => {
    const inputs = [...row.querySelectorAll('input')];
    if (type === 'catalog') return {id: row.dataset.id, name: row.querySelector('.catalog-name').value.trim(), url: inputs.find(input=>input.type==='text'&&input!==row.querySelector('.catalog-name'))?.value.trim()||'', currency: row.querySelector('select')?.value || '', region: row.querySelector('.catalog-region')?.value.trim()||'', enabled: row.querySelector('.catalog-enabled').checked};
    if (type === 'tariff') return {id: row.dataset.id, country: inputs[0].value.trim(), region: inputs[1].value.trim(), price_eur_kwh: Number(inputs[2].value)/fx()};
    const previous=settings.machines[row.dataset.name]||{};
    const value=key=>row.querySelector(`[data-machine-field="${key}"]`)?.value||'';
    return {name:value('name').trim(), machine: {power_w:Number(value('power_w')), purchase_eur:Number(value('purchase_eur'))/fx(), life_hours:Number(value('life_hours')), maintenance_eur_h:Number(value('maintenance_eur_h'))/fx(), serial_number:value('serial_number').trim(), invoice_storage_key:previous.invoice_storage_key||'', invoice_original_name:previous.invoice_original_name||''}};
  });
}
function syncAuthControls() {
  const provider=$('auth-provider').value,authentik=provider==='authentik',oidc=provider==='oidc',external=authentik||oidc;
  $('local-admin-fallback-enabled').checked=true;$('local-admin-fallback-enabled').disabled=true;
  $('authentik-config').classList.toggle('hidden',!authentik);
  $('oidc-config').classList.toggle('hidden',!oidc);
  $('oidc-fqdn').required=oidc;
  $('local-admin-fallback-settings').classList.toggle('hidden',!external);
  $('local-user-create-controls').classList.toggle('hidden',external&&!$('local-admin-fallback-enabled').checked);
  const en=$('language').value==='en';
  $('auth-provider-description').textContent=authentik?(en?'Authentik supplies identity and groups through the trusted reverse proxy.':'Authentik transmet l’identité et les groupes par le proxy inverse de confiance.'):oidc?(en?'An OpenID Connect provider authenticates users and supplies configured claims.':'Un fournisseur OpenID Connect authentifie les utilisateurs et transmet les claims configurées.'):(en?'Users and passwords are managed in this application.':'Les utilisateurs et leurs mots de passe sont gérés dans cette application.');
  $('local-user-description').textContent=external?(en?'Local Admin accounts remain available for recovery. Only local accounts with the Admin group may sign in while SSO is active.':'Les comptes Admin locaux restent disponibles en secours. Seuls les comptes locaux du groupe Admin peuvent se connecter quand le SSO est actif.'):(en?'There is no public registration. New accounts must change their temporary password at first sign-in.':'Il n’y a pas d’inscription publique. Les nouveaux comptes doivent changer leur mot de passe temporaire à la première connexion.');
  document.querySelectorAll('[name="new-user-roles"]').forEach(input=>{input.disabled=external&&input.value!=='admin';if(external&&input.value!=='admin')input.checked=false;});
  $('oidc-secret-status').textContent=settings.app_settings.oidc_client_secret_saved?(en?'An OIDC client secret is encrypted and saved.':'Un secret client OIDC est chiffré et enregistré.'):(en?'No OIDC client secret saved.':'Aucun secret client OIDC enregistré.');
  loadUsers();
}
const roleLabel=role=>({admin:'Admin',quotes:$('language')?.value==='en'?'Quotes':'Devis',billing:$('language')?.value==='en'?'Billing':'Facturation',stock:$('language')?.value==='en'?'Stock management':'GestionStock',budget:'Budget'}[role]||role);
function countryLabel(code,en){if(!code)return'';try{return `${new Intl.DisplayNames([en?'en':'fr'],{type:'region'}).of(code)} (${code})`;}catch{return code;}}
const roleChoices=[['quotes','Devis'],['billing','Facturation'],['budget','Budget'],['admin','Admin'],['stock','GestionStock']];
function roleCheckboxes(selected=[], disabledRoles=[], className='role-checkboxes'){
  const fieldset=document.createElement('fieldset');fieldset.className=className;
  const legend=document.createElement('legend');legend.textContent=$('language')?.value==='en'?'Groups':'Groupes';fieldset.append(legend);
  for(const [value] of roleChoices){const label=document.createElement('label');label.className='checkbox-row';const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.value=value;checkbox.checked=selected.includes(value);checkbox.disabled=disabledRoles.includes(value);label.append(checkbox,document.createTextNode(` ${roleLabel(value)}`));fieldset.append(label);}
  return fieldset;
}
async function loadUsers() {
  const host=$('local-user-list'); if(!host)return;
  const en=$('language').value==='en';
  try{
    const response=await fetch('/api/auth/users'),users=await response.json();if(!response.ok)throw new Error(users.detail||'Impossible de charger les comptes.');
    host.replaceChildren();
    if(!users.length){host.textContent=en?'No local accounts.':'Aucun compte local.';return;}
    for(const user of users){
      const row=document.createElement('div');row.className='local-user-row';
      const identity=document.createElement('div');identity.className='user-identity';const name=document.createElement('b');name.textContent=`${user.display_name} (${user.username})`;const state=document.createElement('small');state.textContent=user.enabled?(en?'Enabled':'Actif'):(en?'Disabled':'Désactivé');if(user.must_change_password)state.textContent+=en?' · password change required':' · changement de mot de passe requis';const activity=document.createElement('small');activity.textContent=user.last_login_at?`${en?'Last login':'Dernière connexion'}: ${(window.radisFormatDate?window.radisFormatDate(user.last_login_at,{dateStyle:'short',timeStyle:'short'}):new Date(user.last_login_at).toLocaleString(en?'en-GB':'fr-BE'))}${user.last_ip?` · IP ${user.last_ip}`:''}${user.country_code?` · ${countryLabel(user.country_code,en)}`:''}${user.provider&&user.provider!=='local'?` · ${user.provider}`:''}`:(en?'Never signed in':'Jamais connecté');identity.append(name,state,activity);
      if(user.managed_by_sso){state.textContent=en?`Managed by ${user.provider}`:`Géré par ${user.provider}`;row.append(identity);host.append(row);continue;}
      const display=document.createElement('input');display.value=user.display_name;display.maxLength=120;display.setAttribute('aria-label',en?'Display name':'Nom affiché');
      const self=window.radisAuth?.user?.username===user.username;
      const roles=roleCheckboxes(user.roles||[user.role],self&&user.roles?.includes('admin')?['admin']:[],'role-checkboxes user-role-checkboxes');roles.setAttribute('aria-label',en?'Groups':'Groupes');
      const enabled=document.createElement('input');enabled.type='checkbox';enabled.checked=user.enabled;enabled.setAttribute('aria-label',en?'Active account':'Compte actif');
      if(self)enabled.disabled=true;
      const saveButton=document.createElement('button');saveButton.type='button';saveButton.className='button button-light';saveButton.textContent=en?'Save':'Enregistrer';saveButton.onclick=async()=>{saveButton.disabled=true;try{const selectedRoles=[...roles.querySelectorAll('input:checked')].map(input=>input.value);const result=await fetch(`/api/auth/users/${encodeURIComponent(user.username)}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({display_name:display.value.trim(),roles:selectedRoles,enabled:enabled.checked})});const body=await result.json();if(!result.ok)throw new Error(body.detail||'Modification impossible.');$('users-status').textContent=en?'Account updated.':'Compte mis à jour.';await loadUsers();}catch(error){$('users-status').textContent=error.message;}finally{saveButton.disabled=false;}};
      const resetButton=document.createElement('button');resetButton.type='button';resetButton.className='history-link';resetButton.textContent=en?'Reset password':'Réinitialiser le mot de passe';resetButton.disabled=self;resetButton.onclick=async()=>{const password=window.prompt(en?'Enter a temporary password with at least 12 characters.':'Saisissez un mot de passe temporaire d’au moins 12 caractères.');if(password===null)return;if(password.length<12){$('users-status').textContent=en?'Use at least 12 characters.':'Le mot de passe temporaire doit contenir au moins 12 caractères.';return;}try{const result=await fetch(`/api/auth/users/${encodeURIComponent(user.username)}/reset-password`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password})});const body=await result.json();if(!result.ok)throw new Error(body.detail||'Réinitialisation impossible.');$('users-status').textContent=en?'Temporary password set; the user must change it at next sign-in.':body.message;await loadUsers();}catch(error){$('users-status').textContent=error.message;}};
      const deleteButton=document.createElement('button');deleteButton.type='button';deleteButton.className='history-link history-delete';deleteButton.textContent=en?'Delete':'Supprimer';deleteButton.disabled=self;deleteButton.onclick=async()=>{if(!window.confirm(en?`Delete account ${user.username}?`:`Supprimer le compte ${user.username} ?`))return;try{const result=await fetch(`/api/auth/users/${encodeURIComponent(user.username)}`,{method:'DELETE'});const body=await result.json();if(!result.ok)throw new Error(body.detail||'Suppression impossible.');$('users-status').textContent=en?'Account deleted.':'Compte supprimé.';await loadUsers();}catch(error){$('users-status').textContent=error.message;}};
      row.append(identity,display,roles,enabled,saveButton,resetButton,deleteButton);host.append(row);
    }
  }catch(error){host.textContent=error.message;}
}
function selectSettingsTab(key, focus=false){
  const buttons=[...document.querySelectorAll('[data-settings-tab]')];
  if(!buttons.some(button=>button.dataset.settingsTab===key))key='quotes';
  for(const button of buttons){const selected=button.dataset.settingsTab===key;button.setAttribute('aria-selected',String(selected));button.tabIndex=selected?0:-1;const panel=$(button.getAttribute('aria-controls'));panel.hidden=!selected;panel.classList.toggle('hidden',!selected);if(selected&&focus)button.focus();}
  try{localStorage.setItem('radis-settings-tab',key);}catch{}
  if(key==='system'&&settingsLoaded)loadBackgroundJobs();
}
function syncNotificationSettings() {
  const frequency=$('notification-frequency')?.value||'daily';
  $('notification-weekday-field')?.classList.toggle('hidden',frequency!=='weekly');
  $('notification-weekdays-field')?.classList.toggle('hidden',frequency!=='selected_days');
}
function initSettingsTabs(){
  const buttons=[...document.querySelectorAll('[data-settings-tab]')];
  buttons.forEach((button,index)=>{button.addEventListener('click',()=>selectSettingsTab(button.dataset.settingsTab));button.addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowRight'?1:-1)+buttons.length)%buttons.length;selectSettingsTab(buttons[next].dataset.settingsTab,true);});});
  let preferred='quotes';try{preferred=localStorage.getItem('radis-settings-tab')||preferred;}catch{}selectSettingsTab(preferred);
}
function initBackgroundJobTabs(){
  const buttons=[...document.querySelectorAll('[data-job-tab]')];
  buttons.forEach((button,index)=>{
    button.addEventListener('click',()=>{
      backgroundJobTab=button.dataset.jobTab;
      backgroundJobTabManual=true;
      backgroundJobPages[backgroundJobTab]=1;
      renderBackgroundJobs(backgroundJobRecords);
    });
    button.addEventListener('keydown',event=>{
      if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;
      event.preventDefault();
      const next=event.key==='Home'?0:event.key==='End'?buttons.length-1:(index+(event.key==='ArrowRight'?1:-1)+buttons.length)%buttons.length;
      buttons[next].click();
      buttons[next].focus();
    });
  });
  $('background-job-previous').addEventListener('click',()=>{
    if(!backgroundJobTab)return;
    backgroundJobPages[backgroundJobTab]=Math.max(1,backgroundJobPages[backgroundJobTab]-1);
    renderBackgroundJobs(backgroundJobRecords);
  });
  $('background-job-next').addEventListener('click',()=>{
    if(!backgroundJobTab)return;
    backgroundJobPages[backgroundJobTab]+=1;
    renderBackgroundJobs(backgroundJobRecords);
  });
}
async function init() {
  initSettingsTabs();
  initBackgroundJobTabs();
  try {
    await window.radisAuthReady;
    settings = await (await fetch('/api/settings')).json();
    settingsLoaded = true;
    settings.catalog_sources ||= []; settings.manual_tariffs ||= []; settings.electricity ||= {rates:{}};
    settings.app_settings ||= {};
    const app = settings.app_settings;
    $('auth-provider').value=app.auth_provider||'local';$('authentik-proxies').value=(app.authentik_trusted_proxy_cidrs||[]).join('\n');
    $('authentik-username-header').value=app.authentik_username_header||'X-authentik-username';$('authentik-groups-header').value=app.authentik_groups_header||'X-authentik-groups';
    $('authentik-admin-group').value=app.authentik_admin_group||'Admin';$('authentik-quotes-group').value=app.authentik_quotes_group||'Devis';$('authentik-billing-group').value=app.authentik_billing_group||'Facturation';
    $('authentik-stock-group').value=app.authentik_stock_group||'GestionStock';$('authentik-budget-group').value=app.authentik_budget_group||'Budget';$('authentik-country-header').value=app.authentik_country_header||'X-GeoIP-Country-Code';
    $('oidc-well-known-url').value=app.oidc_well_known_url||'';$('oidc-client-id').value=app.oidc_client_id||'';$('oidc-fqdn').value=app.oidc_fqdn||'';$('oidc-groups-claim').value=app.oidc_groups_claim||'groups';
    $('oidc-admin-group').value=app.oidc_admin_group||'Admin';$('oidc-quotes-group').value=app.oidc_quotes_group||'Devis';$('oidc-billing-group').value=app.oidc_billing_group||'Facturation';$('oidc-stock-group').value=app.oidc_stock_group||'GestionStock';$('oidc-budget-group').value=app.oidc_budget_group||'Budget';$('oidc-scope').value=app.oidc_scope||'openid email groups';$('oidc-secret-status').textContent=app.oidc_client_secret_saved?'Un secret client OIDC est chiffré et enregistré.':'Aucun secret client OIDC enregistré.';
    $('local-admin-fallback-enabled').checked=app.local_admin_fallback_enabled!==false;$('local-admin-ip-restriction-enabled').checked=Boolean(app.local_admin_ip_restriction_enabled);$('local-admin-allowed-cidrs').value=(app.local_admin_allowed_cidrs||[]).join('\n');
    $('currency').value = app.currency || 'EUR'; $('language').value = app.language || 'fr';
    for (const option of $('currency').options) option.disabled = option.value !== 'EUR' && !settings.currency_rates?.rates?.[option.value];
    $('quote-title').value = app.quote_title || 'Devis — Impression 3D'; $('quote-prefix').value = app.quote_prefix ?? 'RADIS';
    $('invoice-title').value = app.invoice_title || 'Facture — Impression 3D'; $('invoice-prefix').value = app.invoice_prefix || 'RADIS-F';
    $('payment-terms-days').value = app.payment_terms_days ?? 30; $('legal-name').value = app.legal_name || '';
    $('legal-address').value = app.legal_address || ''; $('legal-vat-number').value = app.legal_vat_number || '';
    $('company-country').value=app.company_country||'';configureVatRegimeOptions($('company-country').value,app.vat_regime||'standard');
    $('company-country').addEventListener('change',()=>configureVatRegimeOptions($('company-country').value,'standard'));
    $('vat-regime').addEventListener('change',()=>configureVatRegimeOptions($('company-country').value,$('vat-regime').value));
    $('payment-iban').value = app.payment_iban || '';
    $('default-vat').value = app.default_vat ?? 0; $('default-labor-rate').value=Number(app.default_labor_eur_h??0)*fx();$('default-failure-rate').value=app.default_failure_rate??0;$('default-validity').value = app.default_validity || '30 jours';
    $('electricity-personal-rate').value = app.electricity_personal_rate_eur_kwh == null ? '' : app.electricity_personal_rate_eur_kwh;
    app.custom_fee_templates=Array.isArray(app.custom_fee_templates)?app.custom_fee_templates:[];
    $('site-title').value = app.site_title || 'RADIS Laboratory'; $('page-title').value = app.page_title || 'Calculateur impression 3D';
    $('manyfold-url').value=app.manyfold_url||'';$('manyfold-button-enabled').checked=app.manyfold_button_enabled===true;
    $('tigerstudio-url').value=app.tigerstudio_url||'https://studio.tigersystem.io/';$('tigerstudio-button-enabled').checked=app.tigerstudio_button_enabled!==false;
    $('stock-source').value=app.stock_source||'local';$('tigersystem-email').value=app.tigersystem_email||'';$('tigersystem-password-status').textContent=app.tigersystem_password_saved?'Un mot de passe TigerSystem est chiffré et enregistré.':'Aucun mot de passe TigerSystem enregistré.';
    $('tigersystem-material-vat-enabled').checked=app.tigersystem_material_vat_enabled===true;$('tigersystem-material-vat-rate').value=app.tigersystem_material_vat_rate??21;
    $('time-zone').value=app.time_zone||'Europe/Brussels';$('public-base-url').value=app.public_base_url||'';$('guest-link-days').value=app.guest_link_days||90;
    $('ui-font-body').value=app.ui_font_body_px??16;$('ui-font-small').value=app.ui_font_small_px??11;$('ui-font-table').value=app.ui_font_table_px??10;$('ui-font-title').value=app.ui_font_title_px??26;$('ui-content-width').value=app.ui_content_width_px??1460;$('ui-density').value=app.ui_density||'standard';
    $('contact-email').value=app.contact_email||'';$('contact-phone').value=app.contact_phone||'';$('contact-website').value=app.contact_website||'';
    $('stock-label-printer-name').value=app.stock_label_printer_name||'';$('stock-qr-label-mm').value=app.stock_qr_label_mm||24;$('stock-label-width-mm').value=app.stock_label_width_mm||54;$('stock-label-height-mm').value=app.stock_label_height_mm||17;$('stock-round-printer-model').value=app.stock_round_printer_model||'QL-820NWB';$('stock-round-printer-ip').value=app.stock_round_printer_ip||'';$('stock-round-printer-enabled').checked=app.stock_round_printer_enabled===true;$('stock-description-printer-model').value=app.stock_description_printer_model||'QL-820NWB';$('stock-description-printer-ip').value=app.stock_description_printer_ip||'';$('stock-description-printer-enabled').checked=app.stock_description_printer_enabled===true;
    $('notifications-stock-enabled').checked=app.notifications_stock_enabled!==false;$('notifications-overdue-enabled').checked=app.notifications_overdue_enabled!==false;
    $('notification-email-enabled').checked=Boolean(app.notification_email_enabled);$('notification-recipients').value=(app.notification_recipients||[]).join('\n');
    $('notification-frequency').value=app.notification_frequency||'daily';$('notification-weekday').value=String(app.notification_weekday??0);$('notification-time').value=app.notification_time||'08:00';
    const weekdays=app.notification_weekdays||[app.notification_weekday??0];document.querySelectorAll('[name="notification-weekday-choice"]').forEach(input=>{input.checked=weekdays.map(Number).includes(Number(input.value));});syncNotificationSettings();
    $('currency-rate-status').textContent = currencyRateMessage();
    applyBranding(app);
    renderCatalogs(); renderTariffs(); renderMachines(); renderDefaultFees(); applyLocale($('language').value);
    const smtp = settings.smtp || {};
    $('smtp-host').value = smtp.host || ''; $('smtp-port').value = smtp.port || 587; $('smtp-security').value = smtp.security || 'starttls';
    $('smtp-username').value = smtp.username || ''; $('smtp-sender-email').value = smtp.sender_email || ''; $('smtp-sender-name').value = smtp.sender_name || '';
    $('smtp-password-status').textContent = smtp.password_saved ? 'Un mot de passe SMTP est enregistré.' : 'Aucun mot de passe enregistré.';
    syncAuthControls();
    await loadUsers();
    await refreshDocumentMaintenance();
    await loadBackgroundJobs();
  } catch { $('settings-status').textContent = 'Impossible de charger les réglages.'; }
  $('add-catalog').onclick = () => { settings.catalog_sources = readRows('.catalog-row', 'catalog'); settings.catalog_sources.push({id: crypto.randomUUID(), name:'', url:'', enabled:true, currency:'EUR', region:''}); renderCatalogs(); applyLocale($('language').value||'fr'); };
  $('catalog-discovery-start').onclick = discoverCatalogs;
  $('catalog-discovery-query').addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); discoverCatalogs(); } });
  $('add-tariff').onclick = () => { settings.manual_tariffs = readRows('.tariff-row', 'tariff'); settings.manual_tariffs.push({id:crypto.randomUUID(),country:'',region:'',price_eur_kwh:0}); renderTariffs(); applyLocale($('language').value||'fr'); };
  $('add-default-fee').onclick = () => { settings.app_settings.custom_fee_templates=readDefaultFeeTemplates();settings.app_settings.custom_fee_templates.push({name:'',description:'',price_eur:0});renderDefaultFees();applyLocale($('language').value||'fr'); };
  $('add-machine').onclick = () => { settings.machines = Object.fromEntries(readRows('.machine-row', 'machine').map(item => [item.name, item.machine])); const machine = Object.keys(settings.machines).length + 1; settings.machines[`Nouvelle machine ${machine}`] = {power_w:0,purchase_eur:0,life_hours:1,maintenance_eur_h:0}; renderMachines(); applyLocale($('language').value||'fr'); };
  $('logo-file').addEventListener('change', () => uploadAsset('logo'));
  $('favicon-file').addEventListener('change', () => uploadAsset('favicon'));
  $('save-settings').onclick = save;
  $('update-documents').onclick = migrateDocuments;
  $('run-health-check').onclick = runSystemHealthCheck;
  $('refresh-background-jobs').onclick = loadBackgroundJobs;
  $('test-smtp').onclick = testSmtp;
  $('test-tigersystem').onclick = testTigerSystem;
  $('stock-round-printer-test').onclick = () => testLabelPrinter('round');
  $('stock-description-printer-test').onclick = () => testLabelPrinter('description');
  $('auth-provider').onchange=syncAuthControls;
  $('local-admin-fallback-enabled').onchange=syncAuthControls;
  $('notification-frequency').onchange=syncNotificationSettings;
  $('user-form').addEventListener('submit',async event=>{event.preventDefault();const button=event.currentTarget.querySelector('button[type=submit]');button.disabled=true;try{const roles=[...event.currentTarget.querySelectorAll('[name="new-user-roles"]:checked')].map(input=>input.value);const response=await fetch('/api/auth/users',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:$('new-username').value.trim(),display_name:$('new-display-name').value.trim(),roles,password:$('new-user-password').value})});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Création impossible.');$('users-status').textContent=$('language').value==='en'?`Account ${result.username} created. A password change is required at first sign-in.`:`Compte ${result.username} créé. Changement du mot de passe requis à la première connexion.`;$('user-form').reset();await loadUsers();}catch(error){$('users-status').textContent=error.message;}finally{button.disabled=false;}});
  $('currency').onchange = () => { const previousRate=Number(settings.currency_rates?.rates?.[settings.app_settings.currency||'EUR']||1);settings.app_settings.default_labor_eur_h=Number($('default-labor-rate').value||0)/previousRate;settings.app_settings.custom_fee_templates=readDefaultFeeTemplates(previousRate);settings.app_settings.currency=$('currency').value;$('default-labor-rate').value=Number(settings.app_settings.default_labor_eur_h||0)*fx();renderTariffs();renderMachines();renderDefaultFees();applyLocale($('language').value||'fr');$('currency-rate-status').textContent=currencyRateMessage(); };
  $('language').onchange = () => {settings.app_settings.custom_fee_templates=readDefaultFeeTemplates();configureVatRegimeOptions($('company-country').value,$('vat-regime').value);applyLocale($('language').value);renderDefaultFees(settings.app_settings.custom_fee_templates);$('currency-rate-status').textContent=currencyRateMessage();syncAuthControls();loadUsers();refreshDocumentMaintenance();loadBackgroundJobs();if(lastHealthCheck)runSystemHealthCheck();};
  window.setInterval(()=>{if(document.visibilityState==='visible'&&!$('settings-panel-system').hidden)loadBackgroundJobs();},10000);
}
async function refreshDocumentMaintenance() {
  const status=$('document-maintenance-status'), button=$('update-documents');
  if(!status||!button)return null;
  button.disabled=true;
  try{
    const response=await fetch('/api/documents/maintenance');const state=await response.json();
    if(!response.ok)throw new Error(state.detail||'Contrôle des documents impossible.');
    const en=$('language').value==='en';const quoteCount=Number(state.outdated_quote_count||0),invoiceCount=Number(state.outdated_invoice_count||0);
    button.dataset.quotes=String(quoteCount);button.dataset.invoices=String(invoiceCount);
    button.textContent=en?'Update existing quotes and invoices':'Mettre à jour les devis et factures existants';
    if(!state.outdated_count)status.textContent=en?'All readable quotes and invoices already use the current PDF formats.':'Tous les devis et factures lisibles utilisent déjà le format PDF actuel.';
    else status.textContent=en?`${quoteCount} quote PDF(s) and ${invoiceCount} invoice PDF(s) need an update. Previous PDFs will be archived.`:`${quoteCount} devis et ${invoiceCount} factures doivent être mis à jour. Les anciens PDF seront archivés.`;
    if(state.invoice_update_requires_iban)status.textContent+=en?' Save a valid IBAN to update the invoices. Quote PDFs can still be updated.':' Enregistrez un IBAN valide pour mettre à jour les factures. Les devis peuvent tout de même être mis à jour.';
    if(Number(state.unreadable_count||0))status.textContent+=en?` ${state.unreadable_count} document file(s) could not be read.`:` ${state.unreadable_count} fichier(s) de document sont illisibles.`;
    if(Number(state.newer_version_count||0))status.textContent+=en?` ${state.newer_version_count} document(s) use a newer format and will be left unchanged.`:` ${state.newer_version_count} document(s) utilisent un format plus récent et ne seront pas modifiés.`;
    button.disabled=!state.can_update;
    return state;
  }catch(error){status.textContent=error.message;button.disabled=true;button.dataset.quotes='0';button.dataset.invoices='0';return null;}
}
async function waitForBackgroundJob(jobId, onProgress) {
  const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  for(let attempt=0;attempt<1800;attempt++){
    await pause(1000);
    const response=await fetch(`/api/jobs/${encodeURIComponent(jobId)}`),job=await response.json();
    if(!response.ok)throw new Error(job.detail||'Impossible de suivre la tâche en arrière-plan.');
    if(job.status==='finished')return job.result||{};
    if(job.status==='failed'||job.status==='stopped'||job.status==='canceled')throw new Error(job.error||($('language').value==='en'?'The task failed.':'La tâche a échoué.'));
    onProgress?.(job.status);
  }
  throw new Error('La tâche prend trop de temps. Elle continue en arrière-plan; consultez son état plus tard.');
}
function renderSystemHealth(result) {
  const host=$('health-check-results'),status=$('health-check-status'),en=$('language').value==='en';
  host.replaceChildren();
  if(!result){status.textContent=en?'No check has been run.':'Aucun contrôle lancé.';return;}
  const checkedAt=window.radisFormatDate?window.radisFormatDate(result.checked_at,{dateStyle:'short',timeStyle:'short'}):new Date(result.checked_at).toLocaleString(en?'en-GB':'fr-BE');
  status.textContent=en?`Checked at ${checkedAt} · application v${result.version}`:`Contrôlé le ${checkedAt} · application v${result.version}`;
  const names=en?{database:'PostgreSQL database',settings:'Application settings',documents:'Saved documents',worker:'Background worker'}:{database:'Base PostgreSQL',settings:'Réglages applicatifs',documents:'Documents enregistrés',worker:'Worker en arrière-plan'};
  const states=en?{ok:'OK',warning:'Warning',error:'Error',not_applicable:'Not applicable'}:{ok:'OK',warning:'Avertissement',error:'Erreur',not_applicable:'Sans objet'};
  for(const [key,check] of Object.entries(result.checks||{})){
    const row=document.createElement('div');row.className='system-check-row';row.dataset.status=check.status||'error';
    const name=document.createElement('b');name.textContent=names[key]||key;
    const badge=document.createElement('span');badge.className='job-status';badge.dataset.status=check.status||'error';badge.textContent=states[check.status]||check.status;
    const detail=document.createElement('p');detail.textContent=check.detail||'';
    row.append(name,badge,detail);host.append(row);
  }
  const conclusion=document.createElement('p');conclusion.className=result.status==='error'?'job-error':'job-summary';
  conclusion.textContent=result.status==='error'?(en?'The check found one or more issues. Review the rows above.':'Le contrôle a relevé un ou plusieurs problèmes. Consultez les lignes ci-dessus.'):result.status==='warning'?(en?'The check completed with warnings. Review the worker status.':'Le contrôle est terminé avec des avertissements. Vérifiez le worker.'):(en?'No blocking issues were found.':'Aucun problème bloquant détecté.');
  host.prepend(conclusion);
}
async function runSystemHealthCheck() {
  const button=$('run-health-check'),en=$('language').value==='en';button.disabled=true;
  $('health-check-status').textContent=en?'Checking database, documents and settings…':'Contrôle de la base, des documents et des réglages…';
  try{
    const response=await fetch(`/api/system/health-check?language=${en?'en':'fr'}`),result=await response.json();
    if(!response.ok)throw new Error(result.detail||'Contrôle impossible.');
    lastHealthCheck=result;
    renderSystemHealth(result);
  }catch(error){$('health-check-status').textContent=localizedSettingsError(error.message,en);$('health-check-results').replaceChildren();}
  finally{button.disabled=false;}
}
function jobDate(value,en){if(!value)return en?'not started':'non démarrée';try{return window.radisFormatDate?window.radisFormatDate(value,{dateStyle:'short',timeStyle:'short'}):new Date(value).toLocaleString(en?'en-GB':'fr-BE');}catch{return String(value);}}
function backgroundJobBucket(job){
  if(['queued','started','deferred','scheduled'].includes(job.status))return 'running';
  if(job.partial||['failed','stopped','canceled'].includes(job.status))return 'failed';
  return job.status==='finished'?'finished':'failed';
}
function renderBackgroundJobs(jobs) {
  const host=$('background-jobs-list'),en=$('language').value==='en';host.replaceChildren();
  backgroundJobRecords=Array.isArray(jobs)?jobs:[];
  const groups={finished:[],running:[],failed:[]};
  for(const job of backgroundJobRecords)groups[backgroundJobBucket(job)].push(job);
  for(const key of Object.keys(groups))$(`background-job-count-${key}`).textContent=String(groups[key].length);
  const preferred=groups.failed.length?'failed':groups.running.length?'running':'finished';
  if(!backgroundJobTab||(!backgroundJobTabManual&&!groups[backgroundJobTab].length))backgroundJobTab=preferred;
  const tabButtons=[...document.querySelectorAll('[data-job-tab]')];
  for(const button of tabButtons){
    const selected=button.dataset.jobTab===backgroundJobTab;
    button.setAttribute('aria-selected',String(selected));
    button.tabIndex=selected?0:-1;
  }
  host.setAttribute('aria-labelledby',`background-job-tab-${backgroundJobTab}`);
  const visibleJobs=groups[backgroundJobTab];
  if(!visibleJobs.length){
    const empty={
      finished:en?'No successful tasks.':'Aucune tâche réussie.',
      running:en?'No tasks in progress.':'Aucune tâche en cours.',
      failed:en?'No failed or partial tasks.':'Aucune tâche en échec ou partielle.'
    };
    host.textContent=empty[backgroundJobTab];
    $('background-job-pagination').hidden=true;
    return;
  }
  const pageCount=Math.max(1,Math.ceil(visibleJobs.length/BACKGROUND_JOBS_PER_PAGE));
  backgroundJobPages[backgroundJobTab]=Math.min(backgroundJobPages[backgroundJobTab],pageCount);
  const page=backgroundJobPages[backgroundJobTab];
  const pageStart=(page-1)*BACKGROUND_JOBS_PER_PAGE;
  const pageJobs=visibleJobs.slice(pageStart,pageStart+BACKGROUND_JOBS_PER_PAGE);
  const statuses=en?{queued:'Queued',started:'Running',deferred:'Deferred',scheduled:'Scheduled',finished:'Finished',failed:'Failed',stopped:'Stopped',canceled:'Canceled'}:{queued:'En attente',started:'En cours',deferred:'Différée',scheduled:'Planifiée',finished:'Terminée',failed:'Échec',stopped:'Arrêtée',canceled:'Annulée'};
  for(const job of pageJobs){
    const card=document.createElement('article');card.className='background-job';
    const heading=document.createElement('div');heading.className='background-job-heading';
    const title=document.createElement('h4');const englishTaskLabels={'catalog-refresh':'Refresh catalogues, rates and currency','catalog-discovery':'Search filament catalogues','document-migration':'Migrate document PDFs','document-email':'Send a quote or invoice','stock-import':'Import filament stock','stock-export':'Export filament stock','stock-label-print':'Print stock labels'};title.textContent=en?(englishTaskLabels[job.task_kind]||'Background task'):(job.task_label||'Tâche en arrière-plan');
    const taskResultStatus=job.summary?.status,uncertain=taskResultStatus==='uncertain',failedResult=taskResultStatus==='failed';const badge=document.createElement('span');badge.className='job-status';badge.dataset.status=uncertain?'uncertain':failedResult?'failed':job.partial?'partial':job.status;badge.textContent=uncertain?(en?'Uncertain':'Incertain'):failedResult?(en?'Task failed':'Échec de la tâche'):job.partial?(en?'Partial':'Partielle'):(statuses[job.status]||job.status);
    heading.append(title,badge);card.append(heading);
    const meta=document.createElement('div');meta.className='background-job-meta';meta.textContent=`${en?'Queued':'Mise en file'}: ${jobDate(job.enqueued_at,en)} · ${en?'Started':'Début'}: ${jobDate(job.started_at,en)}${job.ended_at?` · ${en?'Ended':'Fin'}: ${jobDate(job.ended_at,en)}`:''}${job.retry_of?` · ${en?'Retry of':'Relance de'} ${job.retry_of}`:''}`;card.append(meta);
    if(job.progress&&typeof job.progress==='object'){const progress=job.progress,stages=en?{preparing:'Preparing',parsing:'Reading file',importing:'Importing',exporting:'Exporting',printing:'Printing',ready:'Ready'}:{preparing:'Préparation',parsing:'Lecture du fichier',importing:'Import',exporting:'Export',printing:'Impression',ready:'Prêt'};const line=document.createElement('p');line.className='job-summary';line.textContent=`${stages[progress.stage]||progress.stage||''} · ${Number(progress.completed||0)}/${Number(progress.total||0)} (${Number(progress.percent||0)}%)`;card.append(line);}
    if(job.error){const error=document.createElement('p');error.className='job-error';error.textContent=`${en?'Error':'Erreur'}: ${job.error}`;card.append(error);}
    const summary=job.summary||{};const summaryBits=[];
    if(summary.catalog_count!==undefined)summaryBits.push(`${summary.catalog_count} ${en?'filament references':'références filament'}`);
    if(summary.candidate_count!==undefined)summaryBits.push(`${summary.candidate_count} ${en?'catalogue candidate(s)':'catalogue(s) candidat(s)'}`);
    if(summary.rate_limited_count)summaryBits.push(`${summary.rate_limited_count} ${en?'rate-limited request(s)':'requête(s) limitée(s)'}`);
    if(summary.retry_after_seconds)summaryBits.push(`${en?'Retry after':'Reprise après'} ${summary.retry_after_seconds} ${en?'seconds':'secondes'}`);
    if(summary.updated_quote_count!==undefined)summaryBits.push(`${summary.updated_quote_count} ${en?'quotes updated':'devis mis à jour'}`);
    if(summary.updated_invoice_count!==undefined)summaryBits.push(`${summary.updated_invoice_count} ${en?'invoices updated':'factures mises à jour'}`);
    if(summary.blocked_invoice_count)summaryBits.push(`${summary.blocked_invoice_count} ${en?'invoice(s) blocked':'facture(s) bloquée(s)'}`);
    if(summary.error)summaryBits.push(`${en?'Error':'Erreur'}: ${summary.error}`);
    if(summary.imported!==undefined)summaryBits.push(`${summary.imported} ${en?'spool(s) imported':'bobine(s) importée(s)'}`);
    if(summary.duplicates!==undefined)summaryBits.push(`${summary.duplicates} ${en?'duplicate(s) skipped':'doublon(s) ignoré(s)'}`);
    if(summary.renumbered_lots!==undefined&&summary.renumbered_lots)summaryBits.push(`${summary.renumbered_lots} ${en?'lot ID(s) generated':'Lot/ID attribué(s)'}`);
    if(summary.accepted!==undefined&&summary.total!==undefined)summaryBits.push(`${summary.accepted}/${summary.total} ${en?'labels handed to printer':'étiquettes transmises à l’imprimante'}`);
    if(summary.remaining!==undefined&&summary.remaining)summaryBits.push(`${summary.remaining} ${en?'label(s) remaining':'étiquette(s) restante(s)'}`);
    if(summary.filename)summaryBits.push(`${en?'File':'Fichier'}: ${summary.filename}`);
    const errors=[...(summary.errors||[]),...(summary.failed_quotes||[]),...(summary.failed_invoices||[])].filter(Boolean);
    if(errors.length)summaryBits.push(`${errors.slice(0,3).join(' · ')}${errors.length>3?' …':''}`);
    const additionalErrors=Number(summary.errors_count||0)+Number(summary.failed_quotes_count||0)+Number(summary.failed_invoices_count||0)-errors.length;
    if(additionalErrors>0)summaryBits.push(en?`${additionalErrors} more error(s)`:`${additionalErrors} autre(s) erreur(s)`);
    if(summary.electricity_error)summaryBits.push(`CREG: ${summary.electricity_error}`);
    if(summary.currency_error)summaryBits.push(`ECB: ${summary.currency_error}`);
    if(summaryBits.length){const detail=document.createElement('p');detail.className='job-summary';detail.textContent=summaryBits.join(' · ');card.append(detail);}
    if(job.retryable){const actions=document.createElement('div');actions.className='background-job-actions';const retry=document.createElement('button');retry.type='button';retry.className='button button-light';retry.textContent=en?'Retry task':'Relancer la tâche';retry.onclick=async()=>{retry.disabled=true;try{const response=await fetch(`/api/jobs/${encodeURIComponent(job.job_id)}/retry`,{method:'POST'}),result=await response.json();if(!response.ok)throw new Error(result.detail||'Relance impossible.');$('background-jobs-status').textContent=en?'Task queued again.':'Tâche remise en file.';await loadBackgroundJobs();}catch(error){$('background-jobs-status').textContent=error.message;retry.disabled=false;}};actions.append(retry);card.append(actions);}
    host.append(card);
  }
  const pagination=$('background-job-pagination');
  pagination.hidden=pageCount<=1;
  $('background-job-previous').disabled=page<=1;
  $('background-job-next').disabled=page>=pageCount;
  $('background-job-page-label').textContent=en?`Page ${page} of ${pageCount}`:`Page ${page} sur ${pageCount}`;
}
async function loadBackgroundJobs() {
  const host=$('background-jobs-list'),status=$('background-jobs-status'),en=$('language').value==='en';if(!host||!status)return;
  try{const response=await fetch('/api/jobs'),result=await response.json();if(!response.ok)throw new Error(result.detail||'Impossible de charger les tâches.');renderBackgroundJobs(result.jobs||[]);status.textContent=en?`${(result.jobs||[]).length} recent task(s) · history stored in Redis.`:`${(result.jobs||[]).length} tâche(s) récente(s) · historique conservé dans Redis.`;}
  catch(error){host.replaceChildren();status.textContent=error.message;}
}
async function migrateDocuments() {
  const button=$('update-documents'),quoteCount=Number(button.dataset.quotes||0),invoiceCount=Number(button.dataset.invoices||0),en=$('language').value==='en';
  const count=quoteCount+invoiceCount;
  if(count<1||button.disabled)return;
  const prompt=en?`Update ${quoteCount} quote PDF(s) and ${invoiceCount} invoice PDF(s)? Previous PDFs will be kept in the archive.`:`Mettre à jour ${quoteCount} devis et ${invoiceCount} factures ? Les anciens PDF seront conservés dans les archives.`;
  if(!window.confirm(prompt))return;
  button.disabled=true;$('document-maintenance-status').textContent=en?'Updating archived quotes and invoices…':'Mise à jour des devis et factures archivés…';
  try{
    const response=await fetch('/api/documents/maintenance',{method:'POST'});const queued=await response.json();
    if(!response.ok)throw new Error(queued.detail||'Mise à jour des documents impossible.');
    const result=await waitForBackgroundJob(queued.job_id,status=>{$('document-maintenance-status').textContent=en?`Updating saved PDFs (${status})…`:`Mise à jour des PDF enregistrés (${status})…`;});
    const remaining=await refreshDocumentMaintenance();
    const message=en?`${result.updated_quote_count} quote(s) and ${result.updated_invoice_count} invoice(s) updated.`:`${result.updated_quote_count} devis et ${result.updated_invoice_count} factures mis à jour.`;
    let details='';
    const failed=Number(result.failed_quotes?.length||0)+Number(result.failed_invoices?.length||0);
    if(failed)details+=en?` ${failed} document(s) could not be updated.`:` ${failed} document(s) n’ont pas pu être mis à jour.`;
    const failures=[
      ...(Array.isArray(result.failed_quotes)?result.failed_quotes:[]).map(item=>`${en?'Quote':'Devis'} ${item.number||''}: ${String(item.error||'unknown error').slice(0,240)}`),
      ...(Array.isArray(result.failed_invoices)?result.failed_invoices:[]).map(item=>`${en?'Invoice':'Facture'} ${item.invoice_number||''}: ${String(item.error||'unknown error').slice(0,240)}`)
    ];
    if(failures.length)details+=` ${failures.slice(0,4).join(' · ')}${failures.length>4?(en?' · more errors are in the container logs.':' · autres erreurs dans les journaux du conteneur.'):''}`;
    if(result.blocked_invoice_count)details+=en?` ${result.blocked_invoice_count} invoice(s) still need a valid saved IBAN.`:` ${result.blocked_invoice_count} facture(s) attendent un IBAN valide enregistré.`;
    if(remaining?.outdated_count)details+=en?` ${remaining.outdated_count} document(s) still need an update.`:` Il reste ${remaining.outdated_count} document(s) à mettre à jour.`;
    if(remaining?.unreadable_count)details+=en?` ${remaining.unreadable_count} unreadable file(s) were skipped.`:` ${remaining.unreadable_count} fichier(s) illisible(s) ont été ignorés.`;
    if(remaining?.newer_version_count)details+=en?` ${remaining.newer_version_count} newer-format document(s) were left unchanged.`:` ${remaining.newer_version_count} document(s) au format plus récent sont restés inchangés.`;
    $('document-maintenance-status').textContent=message+details;
    await loadBackgroundJobs();
  }catch(error){$('document-maintenance-status').textContent=error.message;button.disabled=false;await loadBackgroundJobs();}
}
async function save() {
  const previousAuthProvider=settings.app_settings.auth_provider||'local';
  const machines = {};
  for (const item of readRows('.machine-row', 'machine')) { if (item.name) machines[item.name] = item.machine; }
  const smtp = {host:$('smtp-host').value.trim(), port:Number($('smtp-port').value), security:$('smtp-security').value,
    username:$('smtp-username').value.trim(), sender_email:$('smtp-sender-email').value.trim(), sender_name:$('smtp-sender-name').value.trim(),
    password:$('smtp-password').value, clear_password:$('smtp-clear-password').checked};
  const personalRateValue = $('electricity-personal-rate').value.trim();
  const app_settings = {...settings.app_settings,quote_title:$('quote-title').value.trim(), quote_prefix:$('quote-prefix').value.trim(), invoice_title:$('invoice-title').value.trim(), invoice_prefix:$('invoice-prefix').value.trim(), payment_terms_days:Number($('payment-terms-days').value), legal_name:$('legal-name').value.trim(), legal_address:$('legal-address').value.trim(), legal_vat_number:$('legal-vat-number').value.trim(), company_country:$('company-country').value, vat_regime:$('vat-regime').value, payment_iban:$('payment-iban').value.replace(/\s+/g,'').toUpperCase(), default_vat:Number($('default-vat').value), default_labor_eur_h:Number($('default-labor-rate').value||0)/fx(), default_failure_rate:Number($('default-failure-rate').value||0), custom_fee_templates:readDefaultFeeTemplates(), electricity_default_region:$('electricity-default-region').value, electricity_personal_rate_eur_kwh:personalRateValue===''?null:Number(personalRateValue), default_validity:$('default-validity').value.trim(), site_title:$('site-title').value.trim(), page_title:$('page-title').value.trim(), manyfold_url:$('manyfold-url').value.trim(), manyfold_button_enabled:$('manyfold-button-enabled').checked, tigerstudio_url:$('tigerstudio-url').value.trim(), tigerstudio_button_enabled:$('tigerstudio-button-enabled').checked, stock_source:$('stock-source').value, tigersystem_email:$('tigersystem-email').value.trim(), tigersystem_password:$('tigersystem-password').value, clear_tigersystem_password:$('tigersystem-clear-password').checked, tigersystem_material_vat_enabled:$('tigersystem-material-vat-enabled').checked, tigersystem_material_vat_rate:Number($('tigersystem-material-vat-rate').value), time_zone:$('time-zone').value.trim(), public_base_url:$('public-base-url').value.trim(),guest_link_days:Number($('guest-link-days').value),contact_email:$('contact-email').value.trim(),contact_phone:$('contact-phone').value.trim(),contact_website:$('contact-website').value.trim(), logo_url:settings.app_settings.logo_url||'/static/logo.svg', favicon_url:settings.app_settings.favicon_url||'/static/favicon.svg', currency:$('currency').value, language:$('language').value,
    ui_font_body_px:Number($('ui-font-body').value),ui_font_small_px:Number($('ui-font-small').value),ui_font_table_px:Number($('ui-font-table').value),ui_font_title_px:Number($('ui-font-title').value),ui_content_width_px:Number($('ui-content-width').value),ui_density:$('ui-density').value,
    auth_provider:$('auth-provider').value,authentik_trusted_proxy_cidrs:$('authentik-proxies').value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean),authentik_username_header:$('authentik-username-header').value.trim(),authentik_groups_header:$('authentik-groups-header').value.trim(),authentik_admin_group:$('authentik-admin-group').value.trim(),authentik_quotes_group:$('authentik-quotes-group').value.trim(),authentik_billing_group:$('authentik-billing-group').value.trim(),authentik_stock_group:$('authentik-stock-group').value.trim(),authentik_budget_group:$('authentik-budget-group').value.trim(),authentik_country_header:$('authentik-country-header').value.trim(),oidc_well_known_url:$('oidc-well-known-url').value.trim(),oidc_fqdn:$('oidc-fqdn').value.trim(),oidc_client_id:$('oidc-client-id').value.trim(),oidc_client_secret:$('oidc-client-secret').value,clear_oidc_client_secret:$('oidc-secret-clear').checked,oidc_groups_claim:$('oidc-groups-claim').value.trim(),oidc_admin_group:$('oidc-admin-group').value.trim(),oidc_quotes_group:$('oidc-quotes-group').value.trim(),oidc_billing_group:$('oidc-billing-group').value.trim(),oidc_stock_group:$('oidc-stock-group').value.trim(),oidc_budget_group:$('oidc-budget-group').value.trim(),oidc_scope:$('oidc-scope').value.trim(),local_admin_fallback_enabled:$('local-admin-fallback-enabled').checked,local_admin_ip_restriction_enabled:$('local-admin-ip-restriction-enabled').checked,local_admin_allowed_cidrs:$('local-admin-allowed-cidrs').value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean),stock_label_printer_name:$('stock-label-printer-name').value.trim(),stock_qr_label_mm:Number($('stock-qr-label-mm').value),stock_label_width_mm:Number($('stock-label-width-mm').value),stock_label_height_mm:Number($('stock-label-height-mm').value),stock_round_printer_enabled:$('stock-round-printer-enabled').checked,stock_round_printer_ip:$('stock-round-printer-ip').value.trim(),stock_round_printer_model:$('stock-round-printer-model').value,stock_description_printer_enabled:$('stock-description-printer-enabled').checked,stock_description_printer_ip:$('stock-description-printer-ip').value.trim(),stock_description_printer_model:$('stock-description-printer-model').value,notifications_stock_enabled:$('notifications-stock-enabled').checked,notifications_overdue_enabled:$('notifications-overdue-enabled').checked,notification_email_enabled:$('notification-email-enabled').checked,notification_recipients:$('notification-recipients').value.split(/[;,\r\n]+/).map(value=>value.trim()).filter(Boolean),notification_frequency:$('notification-frequency').value,notification_weekday:Number($('notification-weekday').value),notification_weekdays:[...document.querySelectorAll('[name="notification-weekday-choice"]:checked')].map(input=>Number(input.value)),notification_time:$('notification-time').value};
  const payload = {machines, catalog_sources:readRows('.catalog-row', 'catalog'), manual_tariffs:readRows('.tariff-row', 'tariff'), app_settings, smtp};
  const en=$('language').value==='en';
  const button = $('save-settings'); button.disabled = true; $('settings-status').textContent = en?'Saving…':'Enregistrement…';
  try {
    const response = await fetch('/api/settings', {method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const result = await response.json(); if (!response.ok) throw new Error(result.detail || 'Enregistrement impossible.');
    $('settings-status').textContent = $('language').value==='en'?'Settings saved.':'Réglages enregistrés.';
    const secretWasSubmitted=Boolean(app_settings.oidc_client_secret),secretWasCleared=Boolean(app_settings.clear_oidc_client_secret);
    const tigerPasswordWasSubmitted=Boolean(app_settings.tigersystem_password),tigerPasswordWasCleared=Boolean(app_settings.clear_tigersystem_password);
    const nextAppSettings={...app_settings};delete nextAppSettings.oidc_client_secret;delete nextAppSettings.clear_oidc_client_secret;delete nextAppSettings.tigersystem_password;delete nextAppSettings.clear_tigersystem_password;
    nextAppSettings.oidc_client_secret_saved=secretWasCleared?false:(secretWasSubmitted||Boolean(settings.app_settings.oidc_client_secret_saved));
    nextAppSettings.tigersystem_password_saved=tigerPasswordWasCleared?false:(tigerPasswordWasSubmitted||Boolean(settings.app_settings.tigersystem_password_saved));
    settings.app_settings=nextAppSettings;settings.machines=machines;renderMachines();applyBranding(nextAppSettings);applyLocale(nextAppSettings.language);await window.radisRefreshExternalSites?.(); $('smtp-password').value = ''; $('smtp-clear-password').checked = false;$('oidc-client-secret').value='';$('oidc-secret-clear').checked=false;$('tigersystem-password').value='';$('tigersystem-clear-password').checked=false;
    $('smtp-password-status').textContent = smtp.clear_password ? (en?'Saved password removed.':'Mot de passe supprimé.') : (smtp.password ? (en?'SMTP password saved.':'Mot de passe SMTP enregistré.') : $('smtp-password-status').textContent);
    $('tigersystem-password-status').textContent=nextAppSettings.tigersystem_password_saved?(en?'A TigerSystem password is encrypted and saved.':'Un mot de passe TigerSystem est chiffré et enregistré.'):(en?'No TigerSystem password saved.':'Aucun mot de passe TigerSystem enregistré.');
    if(previousAuthProvider!==app_settings.auth_provider){$('settings-status').textContent=$('language').value==='en'?'Authentication changed. Sign in again.':'Le système de connexion a changé. Reconnectez-vous.';setTimeout(()=>location.assign('/login'),700);return true;}
    await refreshDocumentMaintenance();
    return true;
  } catch (error) { $('settings-status').textContent = localizedSettingsError(error.message,en); return false; }
  finally { button.disabled = false; }
}
function applyBranding(app) {
  window.applySiteBranding?.(app,app.language||'fr');
  window.applySiteAppearance?.(app);
  $('browser-title').textContent = document.title;
  const favicon=app.favicon_url||'/static/favicon.svg'; $('site-favicon').href = `${favicon}?v=${Date.now()}`;
  const logo = $('site-logo'); logo.src = `${app.logo_url||'/static/logo.svg'}?v=${Date.now()}`; logo.classList.remove('hidden');
  $('logo-preview').src=`${app.logo_url||'/static/logo.svg'}?v=${Date.now()}`; $('favicon-preview').src=`${favicon}?v=${Date.now()}`;
  $('brand-mark').classList.toggle('hidden', Boolean(app.logo_url));
}
function applyLocale(language) {
  const en = language === 'en'; document.documentElement.lang = en ? 'en' : 'fr';
  const enMap = {'Paramètres':'Settings','Retour au calculateur':'Back to calculator','CONFIGURATION':'CONFIGURATION','Sources, machines et e-mail':'Catalogues, printers and email','Ces réglages sont conservés dans le volume de données Docker.':'These settings are stored in the Docker data volume.','Devis et identité du site':'Quotes and site identity','Valeurs utilisées pour les nouveaux devis et l’en-tête des pages.':'Defaults for new quotes and page branding.','Titre des devis':'Quote title','Préfixe de référence':'Reference prefix','TVA par défaut (%)':'Default VAT (%)','Validité par défaut':'Default validity','Devise des devis':'Quote currency','Langue de l’application':'Application language','Titre du site (onglet navigateur)':'Site title (browser tab)','Titre affiché sur les pages':'Page heading','Logo du site':'Site logo','Favicon':'Favicon','Catalogues de filaments':'Filament catalogues','Sources publiques compatibles, dont Shopify, eSUN et ArianePlast.':'Compatible public sources, including Shopify, eSUN and ArianePlast.','Ajouter un catalogue':'Add catalogue','Tarifs électriques personnalisés':'Custom electricity rates','Ajoutez un tarif en €/kWh pour un pays ou une région.':'Add a rate per kWh for a country or region.','Ajouter un tarif':'Add rate','Machines':'Printers','Créez, modifiez ou supprimez des profils de machine.':'Create, edit or remove printer profiles.','Ajouter une machine':'Add printer','Envoi des devis par e-mail (SMTP)':'Send quotes by email (SMTP)','Enregistrer les réglages':'Save settings','Supprimer':'Remove','Nom du catalogue':'Catalogue name','URL du catalogue':'Catalogue URL','Actif':'Enabled','Pays':'Country','Région':'Region','Nom':'Name','Puissance moyenne (W)':'Average power (W)','Durée de vie (h)':'Lifespan (h)','Serveur SMTP':'SMTP server','Sécurité':'Security','Nom d’utilisateur':'Username','Mot de passe SMTP':'SMTP password','Adresse d’expédition':'Sender address','Nom d’expéditeur':'Sender name','Effacer le mot de passe enregistré':'Clear saved password','Adresse pour le test':'Test recipient','Enregistrer et envoyer un e-mail de test':'Save and send test email','Sources, machines et e-mail':'Catalogues, printers and email'};
  Object.assign(enMap, {'Pays de résidence de l’entreprise':'Company country of residence','Choisissez le pays où l’entreprise est établie.':'Choose the country where the business is established.','Régime de TVA':'VAT regime','Les traitements à 0 % liés au client se précisent lors de l’émission de la facture.':'Choose a customer-specific 0% tax treatment when issuing the invoice.','Belgique':'Belgium','France':'France','Autre pays':'Other country'});
  Object.assign(enMap, {'Main-d’œuvre par heure':'Default labor rate','Main-d’œuvre par heure (EUR)':'Default labor rate (EUR/h)','Taux d’échec par défaut (%)':'Default failure rate (%)','Frais personnalisés prédéfinis':'Saved custom fees','Ces lignes seront disponibles dans la liste des frais du calculateur.':'These items will be available in the calculator fee list.','Ajouter un frais':'Add a fee','Nom du frais':'Fee name','Prix':'Price','Affichée sur le devis et la facture':'Shown on the quote and invoice','Facture d’achat':'Purchase invoice','Voir la facture':'View invoice','Compte actif':'Active account'});
  Object.assign(enMap, {'Tarifs électriques':'Electricity rates','Choisissez le tarif proposé par défaut sur les nouveaux devis et configurez le tarif personnel.':'Choose the default tariff for new quotes and configure the personal rate.','Tarif par défaut des nouveaux devis':'Default tariff for new quotes','Tarif personnel (€/kWh)':'Personal rate (€/kWh)','Valeur enregistrée en EUR; elle est convertie selon la devise du devis.':'Stored in EUR; converted to the quote currency.','Personnel':'Personal'});
  Object.assign(enMap, {'Devis, facturation et identité du site':'Quotes, invoicing and site identity','Les valeurs sont rangées par usage pour faciliter leur réglage.':'Settings are grouped by purpose.','Réglages des devis':'Quote settings','Facturation':'Invoicing','Coordonnées de l’émetteur affichées sur les nouvelles factures. Le nom légal et l’adresse sont requis pour émettre une facture.':'Seller details shown on new invoices. The legal name and address are required to issue an invoice.','Préfixe des devis':'Quote prefix','Titre des factures':'Invoice title','Préfixe des factures':'Invoice prefix','Délai de paiement (jours)':'Payment terms (days)','Nom légal de l’émetteur':'Seller legal name','N° TVA de l’émetteur':'Seller VAT number','Adresse de facturation de l’émetteur':'Seller billing address','IBAN du compte à créditer':'IBAN for payments','IBAN complet, vérifié avant enregistrement et imprimé sur les nouvelles factures.':'Full IBAN, validated when saved and printed on new invoices.','Contrôle des devis et factures enregistrés…':'Checking saved quotes and invoices…','Mettre à jour les devis et factures existants':'Update existing quotes and invoices','La mise à jour applique le logo actuellement configuré aux PDF concernés; les anciens PDF sont conservés dans les archives.':'The update applies the currently configured logo to affected PDFs; previous PDFs are kept in the archive.','Identité du site':'Site identity','Envoi des devis et factures par e-mail (SMTP)':'Send quotes and invoices by email (SMTP)'});
  Object.assign(enMap, {'Connexion et utilisateurs':'Login and users','Choisissez les comptes locaux ou Authentik pour contrôler l’accès à l’application.':'Choose local users or Authentik to control application access.','Système de connexion':'Login system','Utilisateurs locaux':'Local users','Les utilisateurs et leurs mots de passe sont gérés dans cette application.':'Users and passwords are managed in this application.','Authentik':'Authentik','Authentik est vérifié côté serveur.':'Authentik is validated on the server.','Renseignez uniquement les réseaux IP de votre proxy inverse. Configurez ce proxy pour supprimer les en-têtes reçus du client puis définir ses propres en-têtes Authentik.':'Enter only the IP networks of your reverse proxy. Configure it to remove client supplied headers and set its own Authentik headers.','Réseaux IP de confiance du proxy (un CIDR par ligne)':'Trusted proxy IP networks (one CIDR per line)','En-tête utilisateur':'Username header','En-tête groupes':'Groups header','Groupe administrateurs':'Admin group','Groupe devis':'Quotes group','Groupe facturation':'Billing group','Comptes locaux':'Local accounts','Il n’y a pas d’inscription publique. Les nouveaux comptes reçoivent un mot de passe temporaire et doivent le changer à la connexion.':'There is no public registration. New accounts get a temporary password that must be changed at sign-in.','Nom d’utilisateur':'Username','Nom affiché':'Display name','Groupe':'Group','Mot de passe temporaire (12 caractères min.)':'Temporary password (12 characters minimum)','Créer le compte':'Create account','Déconnexion':'Sign out','Compte':'Account','Retour au calculateur':'Back to calculator'});
  Object.assign(enMap, {'Paramètres de l’application':'Application settings','Devis':'Quotes','Facturation':'Invoicing','Identité du site':'Site identity','Sources et machines':'Catalogues and printers','E-mail':'Email','Utilisateurs':'Users','Groupes':'Groups','Mes documents':'My documents','Catalogues de filaments':'Filament catalogues','Réglages des devis':'Quote defaults','Facturation':'Invoicing','Identité du site':'Site identity'});
  Object.assign(enMap, {'OIDC (Synology SSO)':'OIDC (Synology SSO)','Configurez ici les proxies de confiance utilisés devant cette application. Le proxy doit remplacer les en-têtes IP et pays transmis par le navigateur.':'Configure the trusted reverse proxies in front of this application. The proxy must replace browser supplied IP and country headers.','Réseaux IP des proxies inverses de confiance (un CIDR par ligne)':'Trusted reverse proxy IP networks (one CIDR per line)','En-tête pays GeoIP transmis par le proxy':'GeoIP country header provided by the proxy','Le compte Admin local reste disponible comme secours avec Authentik/OIDC':'The local Admin account remains available as a recovery option with Authentik/OIDC','Restreindre les connexions Admin locales à des IP/CIDR autorisés':'Restrict local Admin sign-ins to allowed IP/CIDR ranges','Réseaux IP autorisés pour le secours local':'Allowed IP networks for local recovery','Non configuré et désactivé par défaut. Si activé, un CIDR au moins est obligatoire.':'Not configured and disabled by default. At least one CIDR is required when enabled.','Groupe stock':'Stock group','OIDC (Synology SSO)':'OIDC (Synology SSO)','Le numéro de série et la facture d’achat sont accessibles aux administrateurs uniquement.':'Serial numbers and purchase invoices are visible to Admins only.','Contact':'Contact','Coordonnées de contact affichées sur les devis et factures.':'Contact details shown on quotes and invoices.','Imprimantes et étiquettes':'Printers and labels','Imprimante préférée (nom indicatif)':'Preferred printer (label only)','Diamètre étiquette QR (mm)':'QR label diameter (mm)','Étiquette descriptive largeur (mm)':'Descriptive label width (mm)','Étiquette descriptive hauteur (mm)':'Descriptive label height (mm)','Les étiquettes sont des PDF au format réel. Ouvrez-les sur le poste utilisateur et choisissez une Brother QL-810/820 ou toute imprimante PDF/étiquettes.':'Labels are generated as full-size PDFs. Open them on the user workstation and print to a Brother QL-810/820 or another label/PDF printer.','Aucun accès réseau direct à l’imprimante n’est requis.':'No direct network access to the printer is required.'});
  Object.assign(enMap, {'Les PDF restent disponibles. L’impression réseau envoie directement une étiquette à une Brother QL compatible.':'PDF labels remain available. Network printing sends a label directly to a compatible Brother QL printer.','Modèle Brother réseau':'Networked Brother model','Adresse IPv4 privée de l’imprimante':'Printer private IPv4 address','Activer l’impression directe par le réseau':'Enable direct network printing','Le conteneur « radis-brother-print » est inclus dans Compose sans port publié. Utilisez une adresse IPv4 privée et vérifiez que le port TCP 9100 de l’imprimante est accessible depuis Docker. Le service d’impression n’est pas publié sur Internet. Il indique l’envoi des données, pas la fin physique de l’impression. Les médias pris en charge sont les étiquettes rondes Brother DK-1202 de 24 mm (QR) et 17 × 54 mm (descriptive).':'The “radis-brother-print” container is included in Compose and exposes no host port. Use a private IPv4 address and ensure TCP port 9100 is reachable from Docker. The print service is not exposed to the Internet. It confirms data was sent, not that physical printing has finished. Supported media: Brother DK-1202 24 mm round labels (QR) and 17 × 54 mm labels (details).','Renseignez l’adresse IP privée de l’imprimante Brother avant d’activer l’impression directe.':'Enter the Brother printer private IP before enabling direct printing.','Saisissez une adresse IPv4 privée pour l’imprimante Brother.':'Enter a private IPv4 address for the Brother printer.','L’imprimante doit utiliser une adresse IPv4 privée du réseau local.':'The printer must use a private IPv4 address on the local network.','Choisissez un modèle Brother QL-810W ou QL-820NWB.':'Choose a Brother QL-810W or QL-820NWB model.'});
  Object.assign(enMap, {'Configurez une imprimante pour chaque format si nécessaire.':'Configure a separate printer for each label format if needed.','Nom indicatif de l’imprimante':'Printer name (for reference)','Diamètre étiquette QR PDF (mm)':'QR PDF label diameter (mm)','Étiquette descriptive PDF largeur (mm)':'Description PDF label width (mm)','Étiquette descriptive PDF hauteur (mm)':'Description PDF label height (mm)','Modèle Brother pour QR rond':'Brother model for round QR labels','IPv4 privée — imprimante QR':'Private IPv4 — QR printer','Activer l’impression directe des QR ronds':'Enable direct printing of round QR labels','Modèle Brother pour 17 × 54 mm':'Brother model for 17 × 54 mm labels','IPv4 privée — imprimante 17 × 54 mm':'Private IPv4 — 17 × 54 mm printer','Activer l’impression directe 17 × 54 mm':'Enable direct printing of 17 × 54 mm labels','Le conteneur « radis-brother-print » est inclus dans Compose sans port publié. Chaque format peut utiliser sa propre Brother QL-810W ou QL-820NWB et sa propre adresse IPv4 privée. Vérifiez que TCP 9100 est accessible depuis Docker. Le pont indique l’envoi des données, pas la fin physique de l’impression. Médias pris en charge : DK-1202 rond de 24 mm (QR) et 17 × 54 mm (descriptif).':'The “radis-brother-print” container is included in Compose and exposes no host port. Each format can use its own Brother QL-810W or QL-820NWB and private IPv4 address. Ensure TCP 9100 is reachable from Docker. The bridge confirms data was sent, not that physical printing has finished. Supported media: DK-1202 24 mm round (QR) and 17 × 54 mm (details).','Renseignez l’adresse IP privée de l’imprimante QR avant d’activer l’impression directe.':'Enter the QR printer private IP before enabling direct printing.','Renseignez l’adresse IP privée de l’imprimante descriptive avant d’activer l’impression directe.':'Enter the description printer private IP before enabling direct printing.'});
  Object.assign(enMap, {'Étiquettes rondes — QR 24 mm':'Round labels — 24 mm QR','Étiquettes descriptives — 17 × 54 mm':'Description labels — 17 × 54 mm','Modèle Brother':'Brother model','IPv4 privée':'Private IPv4','Imprimer une étiquette test':'Print a test label','Le test envoie une étiquette fictive à l’adresse et au modèle actuellement saisis, sans enregistrer les réglages. Vérifiez qu’elle sort sur le rouleau chargé.':'The test sends a fictitious label to the currently entered address and model without saving the settings. Check that it comes out on the loaded roll.'});
  Object.assign(enMap, {
    'Notifications':'Notifications','Alertes et récapitulatif interne':'Alerts and internal digest',
    'Le worker contrôle le stock et les échéances une fois par jour; les modifications de stock et de facture recalculent les alertes immédiatement. Elles sont visibles selon les groupes autorisés.':'The worker checks stock and due dates once a day; stock and invoice changes recalculate alerts immediately. Alerts are visible to the authorized groups.',
    'Activer les alertes de stock bas':'Enable low-stock alerts','Activer les alertes de factures en retard':'Enable overdue invoice alerts',
    'Envoyer un récapitulatif par e-mail interne':'Send an internal email digest','Adresses e-mail internes':'Internal email addresses',
    'Une adresse par ligne ou séparées par une virgule. Aucun e-mail client ni lien invité n’est envoyé.':'One address per line or separated by commas. No customer email or guest link is included.',
    'Le récapitulatif indique les articles et quantités sous le seuil ainsi que les références et échéances des factures en retard. Choisissez des boîtes réservées aux personnes autorisées.':'The digest includes low-stock item names and quantities, plus overdue invoice references and due dates. Use mailboxes restricted to authorized staff.',
    'Fréquence':'Frequency','Quotidienne':'Daily','Hebdomadaire':'Weekly','Jours choisis':'Selected days',
    'Jour du récapitulatif hebdomadaire':'Weekly digest day','Jours du récapitulatif':'Digest days','Heure d’envoi (fuseau du site)':'Send time (site time zone)',
    'Lundi':'Monday','Mardi':'Tuesday','Mercredi':'Wednesday','Jeudi':'Thursday','Vendredi':'Friday','Samedi':'Saturday','Dimanche':'Sunday',
    'Le récapitulatif est envoyé uniquement lorsqu’il y a des alertes actives. Un envoi réussi est enregistré par période. Après un échec SMTP confirmé, le worker retente l’envoi après au moins une heure. Si l’envoi est incertain, il ne le renvoie pas automatiquement.':'The digest is sent only when there are active alerts. Successful sends are recorded per period. After a confirmed SMTP failure, the worker retries after at least one hour. Uncertain sends are never retried automatically.',
    'Système':'System','Contrôle après mise à jour':'Post-update check',
    'OIDC (OpenID Connect)':'OIDC (OpenID Connect)',
    'Configurez le document de découverte OpenID Connect, l’identifiant et le secret du client. Déclarez l’URL de retour exacte :':'Configure the OpenID Connect discovery document, client ID and secret. Register this exact callback URL:',
    'Un fournisseur OpenID Connect authentifie les utilisateurs et transmet les claims configurées.':'An OpenID Connect provider authenticates users and supplies the configured claims.',
    'FQDN du répertoire':'Directory FQDN','Obligatoire en mode OIDC. Le suffixe @FQDN est retiré des noms d’utilisateur et de groupes.':'Required for OIDC. The @FQDN suffix is removed from usernames and groups.',
    'Saisissez l’adresse source du pair direct telle qu’elle apparaît dans les journaux de l’application : elle peut différer de l’adresse de Caddy si Docker ou un NAT la remplace. Par exemple, si vos journaux indiquent 172.31.0.1, saisissez 172.31.0.1/32; cette valeur est propre à cette installation et ne convient pas à tous. Les en-têtes X-Forwarded-For et Authentik ne sont acceptés que depuis les adresses listées. Si le pair est une passerelle Docker, limitez aussi l’accès au port publié de l’application au seul proxy inverse dans le pare-feu. Évitez les plages larges sans vérification.':'Enter the direct peer source address shown in the application logs. It may differ from Caddy’s address if Docker or NAT rewrites it. For example, if your logs show 172.31.0.1, enter 172.31.0.1/32; this value is specific to that installation and is not universal. X-Forwarded-For and Authentik headers are accepted only from listed addresses. If the peer is a Docker gateway, also restrict the published application port in your firewall so only the reverse proxy can reach it. Avoid broad ranges unless verified.',
    'Adresse source observée/32':'Observed peer address/32',
    'Après avoir configuré le proxy de confiance, reconnectez-vous et relevez l’IP affichée dans Dernière connexion : c’est cette IP du navigateur qu’il faut autoriser ici, pas l’IP de Caddy ou de la passerelle Docker. Désactivé par défaut; si activé, un CIDR au moins est obligatoire.':'After configuring the trusted proxy, sign in again and check the IP shown in Last sign-in. Allow that browser IP here, not Caddy’s or the Docker gateway’s IP. Disabled by default; at least one CIDR is required if enabled.',
    'Saisissez le FQDN du répertoire utilisé par les claims OIDC, par exemple ldap.example.org.':'Enter the directory FQDN used in OIDC claims, for example ldap.example.org.',
    'Saisissez l’URL HTTPS du document OIDC well-known du fournisseur.':'Enter the provider’s HTTPS OIDC well-known URL.'
  });
  Object.assign(enMap, {'Fuseau horaire de l’application':'Application time zone','L’heure vient de l’horloge du NAS/serveur Docker. Synchronisez-la avec un serveur NTP dans DSM; ce réglage choisit le fuseau des références et affichages.':'Time comes from the NAS/Docker host clock. Synchronize it with an NTP server in DSM; this setting selects the time zone for references and displays.'});
  Object.assign(enMap, {'Rétention de l’accès en ligne (jours)':'Online document access retention (days)','Durée pendant laquelle le client peut consulter les devis et factures via le lien invité, à partir de l’envoi. L’historique interne reste conservé.':'How long customers can view quotes and invoices through the guest link after it is sent. Internal history is retained.','Groupe budget':'Budget group'});
  Object.assign(enMap, {'Apparence / CSS':'Appearance / CSS','Apparence et CSS':'Appearance and CSS','Ajustez les tailles de texte, la largeur des pages et l’espacement de l’interface.':'Adjust text sizes, page width and interface spacing.','Taille du texte général (px)':'Main text size (px)','Texte courant et valeur de base.':'Body text and base size.','Taille du texte secondaire (px)':'Secondary text size (px)','Descriptions, notes et informations secondaires.':'Descriptions, notes and secondary information.','Taille du texte des tableaux (px)':'Table text size (px)','Taille des titres de page (px)':'Page title size (px)','Largeur maximale des pages (px)':'Maximum page width (px)','Espacement de l’interface':'Interface spacing','Compact':'Compact','Standard':'Standard','Confortable':'Comfortable','Ces réglages sont appliqués à toutes les pages après enregistrement. Aucun code CSS libre n’est exécuté.':'These settings apply across all pages after saving. Arbitrary CSS code is never executed.'});
  Object.assign(enMap, {'Sites externes':'External sites','Configurez les raccourcis vers les autres outils de votre atelier.':'Configure shortcuts to other workshop tools.','URL de Manyfold':'Manyfold URL','Adresse complète en HTTP ou HTTPS. Le raccourci s’ouvre dans un nouvel onglet.':'Full HTTP or HTTPS address. The shortcut opens in a new tab.','Afficher le bouton Manyfold dans le header':'Show the Manyfold button in the header','Le bouton apparaît pour les utilisateurs connectés si l’option est activée et qu’une URL valide est enregistrée.':'The button appears for signed-in users when enabled and a valid URL is saved.'});
  Object.assign(enMap, {'URL de TigerStudio':'TigerStudio URL','Afficher le bouton TigerStudio dans le header':'Show the TigerStudio button in the header','https://studio.tigersystem.io/':'https://studio.tigersystem.io/','Ajouter la TVA au prix HT TigerSystem dans les devis':'Add VAT to TigerSystem excl. VAT prices in quotes','Taux de TVA à ajouter (%)':'VAT rate to add (%)','Appliqué uniquement au prix produit TigerSystem utilisé pour calculer le coût matière du devis. Un prix forcé est considéré comme final.':'Applied only to TigerSystem product prices used to calculate quote material costs. An override price is treated as final.','Les prix produit lus dans TigerSystem sont hors TVA. Le mot de passe est chiffré dans le volume Docker. Utilisez un compte TigerSystem avec une connexion e-mail/mot de passe activée; la lecture de l’inventaire dépend des autorisations de ce compte.':'TigerSystem product prices are excluding VAT. The password is encrypted in Docker storage. Use a TigerSystem account with email/password sign-in enabled; inventory access depends on that account’s permissions.'});
  Object.assign(enMap, {
    'Sections des paramètres':'Settings sections','Devis — Impression 3D':'3D Printing Quote','Facture — Impression 3D':'3D Printing Invoice',
    '30 jours':'30 days','Nom de l’entreprise':'Company name','Rue, code postal, ville, pays':'Street, postal code, city, country',
    'Calculateur impression 3D':'3D Printing Cost Calculator','Aperçu du logo':'Logo preview','Aperçu du favicon':'Favicon preview',
    'Laisser vide pour conserver':'Leave blank to keep the saved value.',
    'USD — Dollar américain':'USD — US dollar','GBP — Livre sterling':'GBP — Pound sterling','CHF — Franc suisse':'CHF — Swiss franc',
    'CAD — Dollar canadien':'CAD — Canadian dollar','AUD — Dollar australien':'AUD — Australian dollar','JPY — Yen japonais':'JPY — Japanese yen','Pologne':'Poland','Auto / À confirmer':'Auto / To confirm',
    'Valeurs utilisées par défaut pour les nouveaux devis et le calculateur.':'Defaults for new quotes and the calculator.',
    'Coordonnées imprimées sur les nouvelles factures. Le nom légal et l’adresse sont requis pour émettre une facture.':'Details printed on new invoices. The legal name and address are required to issue an invoice.',
    'Logo, titres et favicon affichés sur les pages et documents.':'Logo, titles and favicon displayed on pages and documents.',
    'Domaine HTTPS public':'Public HTTPS domain','Base des liens invités envoyés avec les devis et factures.':'Base URL for guest links sent with quotes and invoices.',
    'Validité des liens invités (jours)':'Guest link validity (days)',
    'PNG, JPEG ou WebP · 5 Mo max · redimensionné à 1200 × 360 max.':'PNG, JPEG or WebP · 5 MB maximum · resized to 1200 × 360 maximum.',
    'PNG, JPEG ou WebP · 5 Mo max · converti en icône 128 × 128.':'PNG, JPEG or WebP · 5 MB maximum · converted to a 128 × 128 icon.',
    'Ces réglages sont appliqués à toutes les pages après enregistrement. Ils utilisent des options contrôlées; aucun code CSS libre n’est exécuté.':'These settings apply across all pages after saving. They use controlled options; arbitrary CSS code is never executed.',
    'Le mot de passe SMTP est chiffré dans le stockage du container et n’est jamais réaffiché.':'The SMTP password is encrypted in container storage and is never shown again.',
    'Aucune (réseau de confiance)':'None (trusted network)','Coordonnées de contact':'Contact details',
    'Ces informations apparaissent sur les devis et factures, en complément des coordonnées légales.':'These details appear on quotes and invoices alongside the legal information.',
    'E-mail de contact':'Contact email','Téléphone':'Phone','Site web':'Website',
    'Imprimantes et étiquettes de stock':'Printers and stock labels',
    'Format initial : QR rond 24 mm et étiquette descriptive 54 × 17 mm. Aucun accès réseau direct à l’imprimante n’est requis.':'Default sizes: 24 mm round QR and 54 × 17 mm descriptive label. The printer does not need direct network access.',
    'Authentik (proxy de confiance)':'Authentik (trusted proxy)',
    'Configurez le proxy pour supprimer les en-têtes reçus du client puis définir ses propres en-têtes Authentik.':'Configure the proxy to remove headers supplied by the client and then set its own Authentik headers.',
    'Pour Synology SSO, activez OIDC dans SSO Server, créez une application et utilisez son Well-known URL, son Application ID et son secret. Déclarez l’URL de retour exacte :':'For Synology SSO, enable OIDC in SSO Server, create an application and use its well-known URL, Application ID and secret. Register this exact callback URL:',
    'sur votre domaine public HTTPS.':'on your public HTTPS domain.',
    'URL OIDC Well-known':'OIDC well-known URL','Application ID / Client ID':'Application ID / Client ID',
    'Secret client':'Client secret','Effacer le secret enregistré':'Clear saved secret','Nom de la claim groupes':'Groups claim name','Scopes OIDC':'OIDC scopes',
    'Chargement des comptes…':'Loading accounts…','Projet par RADIS Laboratory':'Project by RADIS Laboratory',
    'Les tarifs catalogues restent des estimations; vérifiez le prix final auprès du fournisseur.':'Catalogue prices are estimates; verify the final price with the supplier.'
  });
  Object.assign(enMap, {
    'Système':'System','Contrôle après mise à jour':'Post-update check',
    'Vérifiez que PostgreSQL, les réglages, les documents et la file de tâches restent accessibles après une nouvelle version.':'Check that PostgreSQL, settings, documents and the task queue remain accessible after an update.',
    'Lancer le contrôle':'Run check','Aucun contrôle lancé.':'No check has been run.',
    'Tâches en arrière-plan':'Background tasks','Consultez les actualisations, migrations, envois d’e-mails et imports/exports du stock lancés par le worker, avec leur progression. Les tâches en échec ou partielles peuvent être relancées depuis leur page de gestion. Après une exécution complètement réussie, les anciennes erreurs et tâches partielles du même type sont retirées de la liste; les anciennes réussites restent visibles.':'Review worker refreshes, migrations, email sends and stock imports/exports, including their progress. Failed or partial tasks can be retried from their management page. After a task of the same type completes successfully, older failed and partial entries are removed from the list; previous successful runs remain visible.',
    'État des tâches':'Task status','Réussies':'Successful','En cours':'In progress','Échecs':'Failed','Précédent':'Previous','Suivant':'Next',
    'Actualiser':'Refresh','Contrôle de la base, des documents et des réglages…':'Checking database, documents and settings…',
    'Base PostgreSQL':'PostgreSQL database','Réglages applicatifs':'Application settings','Documents enregistrés':'Saved documents','Worker en arrière-plan':'Background worker',
    'Relancer la tâche':'Retry task','Aucune tâche récente.':'No recent background tasks.','Erreur':'Error','Avertissement':'Warning','Sans objet':'Not applicable','OK':'OK'
  });
  Object.assign(enMap, {
    'Découvrir un catalogue':'Discover a catalogue',
    'Indiquez une marque connue ou l’URL HTTPS publique d’une boutique pour rechercher ses collections et fiches produit.':'Enter a supported brand or the public HTTPS URL of a shop to find its collections and product pages.',
    'Marque ou URL':'Brand or URL','Rechercher les catalogues':'Search catalogues','Bambu Lab, SUNLU ou https://boutique.example/collections/filament':'Bambu Lab, SUNLU or https://shop.example/collections/filament',
    'La recherche s’exécute dans le worker. Les résultats indiquent le nombre de références tarifées, la devise et le marché détectés. Pour les autres marques, collez une URL publique HTTPS.':'The worker performs the search. Results show the number of priced references, detected currency and market. For other brands, paste a public HTTPS URL.',
    'Marché à confirmer':'Market to confirm','Marché / région':'Market / region','Europe, Belgique, États-Unis…':'Europe, Belgium, United States…','Devise des prix':'Price currency','À confirmer':'To confirm',
    'Les actualisations manuelles sont réservées aux Admins. Les prix non-EUR sont convertis en EUR depuis les taux BCE. Gardez cette ligne et son identifiant lorsque l’URL change : l’ancien catalogue reste utilisable si la nouvelle adresse échoue; après réussite, les références disparues sont archivées.':'Manual refreshes are Admin-only. Non-EUR prices are converted to EUR using ECB rates. Keep this row and its ID when changing the URL: the previous catalogue remains available if the new address fails; after a successful refresh, missing references are archived.'
  });
  Object.assign(enMap, {'Source du stock':'Stock source','Choisissez la source des bobines de filament. En mode TigerSystem, les matériels, catégories et leur historique restent gérés localement dans RADIS.':'Choose the source for filament spools. In TigerSystem mode, materials, categories and their history remain managed locally in RADIS.','Stock utilisé':'Stock source','Stock local RADIS':'RADIS local stock','Filaments TigerSystem':'TigerSystem filaments','TigerSystem remplace uniquement les filaments; le stock matériel local reste disponible et modifiable.':'TigerSystem replaces filaments only; local materials remain available and editable.','Compte TigerSystem — adresse e-mail':'TigerSystem account email','Mot de passe TigerSystem':'TigerSystem password','Laisser vide pour conserver':'Leave blank to keep saved password','Effacer le mot de passe enregistré':'Clear saved password','Aucun mot de passe TigerSystem enregistré.':'No TigerSystem password saved.','Un mot de passe TigerSystem est chiffré et enregistré.':'A TigerSystem password is encrypted and saved.','Tester la connexion TigerSystem':'Test TigerSystem connection','Le mot de passe est chiffré dans le volume Docker. Utilisez un compte TigerSystem avec une connexion e-mail/mot de passe activée; la lecture de l’inventaire dépend des autorisations de ce compte.':'The password is encrypted in Docker storage. Use a TigerSystem account with email/password sign-in enabled; inventory access depends on that account’s read permissions.'});
  Object.assign(enMap, {
    'Français':'French',
    'Choisissez le pays d’établissement de l’émetteur de la facture.':'Choose the country where the invoice issuer is established.',
    'Le pays et le régime configurent les mentions par défaut ; le traitement dépend aussi de chaque opération.':'The country and VAT regime set default wording; the correct treatment also depends on each transaction.',
    'Les PDF restent disponibles. Configurez une imprimante pour chaque format si nécessaire.':'PDF labels remain available. Configure a printer for each label format if needed.',
    'Le test envoie une étiquette fictive à l’adresse et au modèle actuellement saisis, sans enregistrer les réglages. Vérifiez qu’elle sort sur le rouleau chargé. Le conteneur « radis-brother-print » n’ouvre aucun port sur l’hôte et ne peut joindre ni PostgreSQL ni Redis. Il ne voit que son jeton et les adresses des imprimantes autorisées dans des volumes Docker dédiés, en lecture seule. Chaque format peut utiliser sa propre Brother QL-810W ou QL-820NWB et sa propre adresse IPv4 privée. Le NAS doit autoriser TCP 9100 depuis le réseau Docker du pont vers les seules IP des imprimantes; le pont indique l’envoi des données, pas la fin physique de l’impression. Médias pris en charge : DK-1202 rond de 24 mm (QR) et 17 × 54 mm (descriptif).':'The test sends a sample label to the entered printer address and model without saving the settings. Check that it prints on the loaded roll. The “radis-brother-print” container publishes no host port and cannot connect to PostgreSQL or Redis. It can access only its token and the allowed printer addresses in dedicated, read-only Docker volumes. Each label format can use its own Brother QL-810W or QL-820NWB and private IPv4 address. The NAS must allow TCP 9100 from the printer bridge network to the printer IP addresses only. The bridge confirms that data was sent, not that printing physically completed. Supported media: 24 mm round Brother DK-1202 labels (QR) and 17 × 54 mm descriptive labels.'
  });
  const map = en ? enMap : Object.fromEntries(Object.entries(enMap).map(([fr,english])=>[english,fr]));
  const walker=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
  while(walker.nextNode()){const node=walker.currentNode;if(node.__frText===undefined)node.__frText=node.nodeValue;const source=node.__frText.trim();let translated=map[source];if(en&&!translated){translated=source.replace(/^Prix achat/, 'Purchase price').replace(/^Entretien \(/, 'Maintenance (').replace(/^Prix (EUR|USD|GBP|CHF|CAD|AUD|JPY)\/kWh/, 'Rate $1/kWh').replace(/^Prix \((EUR|USD|GBP|CHF|CAD|AUD|JPY)\)$/, 'Price ($1)');}if(translated)node.nodeValue=node.__frText.replace(source,translated);else if(!en)node.nodeValue=node.__frText;}
  for(const node of document.querySelectorAll('[placeholder],[title],[aria-label],[alt]')){
    node.__radisFrAttributes ||= {};
    for(const attribute of ['placeholder','title','aria-label','alt']){
      if(!node.hasAttribute(attribute))continue;
      if(node.__radisFrAttributes[attribute]===undefined)node.__radisFrAttributes[attribute]=node.getAttribute(attribute);
      const original=node.__radisFrAttributes[attribute];
      const translated=en?map[original]:original;
      if(translated)node.setAttribute(attribute,translated);
    }
  }
  const laborLabel=$('default-labor-rate-label');if(laborLabel?.firstChild)laborLabel.firstChild.nodeValue=`${en?'Default labor rate':'Main-d’œuvre par heure'} (${$('currency').value||'EUR'}/h)`;
  renderElectricityDefault();
  if($('default-validity').value==='30 jours')$('default-validity').value=en?'30 days':'30 jours';
  if($('quote-title').value==='Devis — Impression 3D'||$('quote-title').value==='3D Printing Quote')$('quote-title').value=en?'3D Printing Quote':'Devis — Impression 3D';
  if($('invoice-title').value==='Facture — Impression 3D'||$('invoice-title').value==='3D Printing Invoice')$('invoice-title').value=en?'3D Printing Invoice':'Facture — Impression 3D';
  if($('page-title').value==='Calculateur impression 3D'||$('page-title').value==='3D Printing Cost Calculator')$('page-title').value=en?'3D Printing Cost Calculator':'Calculateur impression 3D';
  if(catalogDiscoveryResult)renderCatalogDiscoveryResults(catalogDiscoveryResult);
  $('time-zone').placeholder=en?'Europe/Brussels or UTC':'Europe/Brussels ou UTC';
}
async function uploadAsset(kind) {
  const input=$(kind==='logo'?'logo-file':'favicon-file'); const file=input.files?.[0];
  if(!file)return;
  const en=$('language').value==='en';
  if(file.size>5*1024*1024){$('asset-upload-status').textContent=en?'The file exceeds the 5 MB limit.':'Le fichier dépasse la limite de 5 Mo.';input.value='';return;}
  const body=new FormData();body.append('file',file);
  $('asset-upload-status').textContent=en?`Uploading and resizing the ${kind}…`:`Envoi et redimensionnement du ${kind==='logo'?'logo':'favicon'}…`;
  try{
    const response=await fetch(`/api/settings/assets/${kind}`,{method:'POST',body});const result=await response.json();
    if(!response.ok)throw new Error(result.detail||(en?'Upload rejected.':'Téléversement refusé.'));
    const key=kind==='logo'?'logo_url':'favicon_url';settings.app_settings[key]=result.url;applyBranding(settings.app_settings);
    $('asset-upload-status').textContent=en?`Image saved (${result.width} × ${result.height} px, ${Math.ceil(result.size_bytes/1024)} KB after resizing).`:`Image enregistrée (${result.width} × ${result.height} px, ${Math.ceil(result.size_bytes/1024)} Ko après redimensionnement).`;
  }catch(error){$('asset-upload-status').textContent=localizedSettingsError(error.message,en);}
  finally{input.value='';}
}
async function testLabelPrinter(labelKind) {
  const en=$('language').value==='en';
  const round=labelKind==='round';
  const prefix=round?'stock-round-printer':'stock-description-printer';
  const button=$(`${prefix}-test`);
  const status=$(`${prefix}-test-status`);
  const format=round?'qr':'description';
  button.disabled=true;
  status.textContent=en?'Sending a test label…':'Envoi de l’étiquette test…';
  try {
    const response=await fetch('/api/settings/test-print',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({format,printer_ip:$(`${prefix}-ip`).value.trim(),model:$(`${prefix}-model`).value})});
    const result=await response.json();
    if(!response.ok)throw new Error(result.detail||(en?'The printer test failed.':'Le test d’impression a échoué.'));
    status.textContent=en?'Test sent to the printer. Check the printed label.':result.message;
  } catch(error) {
    status.textContent=localizedSettingsError(error.message,en);
  } finally {
    button.disabled=false;
  }
}
async function testSmtp() {
  const en=$('language').value==='en';
  const recipient = $('smtp-test-recipient').value.trim();
  if (!recipient) { $('smtp-test-status').textContent = en?'Enter the email address that should receive the test.':'Saisissez l’adresse qui doit recevoir le test.'; return; }
  const button = $('test-smtp'); button.disabled = true; $('smtp-test-status').textContent = en?'Saving settings and sending the test…':'Enregistrement et envoi du test…';
  try {
    if (!await save()) throw new Error($('settings-status').textContent);
    const response = await fetch('/api/settings/test-smtp', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({recipient})});
    const result = await response.json(); if (!response.ok) throw new Error(result.detail || (en?'SMTP test failed.':'Le test SMTP a échoué.'));
    $('smtp-test-status').textContent = en?'Test email sent successfully.':result.message;
  } catch (error) { $('smtp-test-status').textContent = localizedSettingsError(error.message,en); }
  finally { button.disabled = false; }
}
async function testTigerSystem() {
  const en=$('language').value==='en',button=$('test-tigersystem'),status=$('tigersystem-test-status');
  button.disabled=true;status.textContent=en?'Checking TigerSystem connection…':'Vérification de la connexion TigerSystem…';
  try{
    const response=await fetch('/api/settings/tigersystem/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:$('tigersystem-email').value.trim(),password:$('tigersystem-password').value})});
    const result=await response.json();if(!response.ok)throw new Error(result.detail||(en?'TigerSystem connection failed.':'La connexion TigerSystem a échoué.'));
    status.textContent=en?`Connection successful · ${result.spool_count} spool(s) found.`:`Connexion réussie · ${result.spool_count} bobine(s) trouvée(s).`;
  }catch(error){status.textContent=localizedSettingsError(error.message,en);}
  finally{button.disabled=false;}
}
document.addEventListener('DOMContentLoaded', init);
