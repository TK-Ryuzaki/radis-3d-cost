const $ = (id) => document.getElementById(id);
let data = null;
let latestCalculation = null;
let timer = null;
let quoteCache = [];
let invoiceCache = [];
let quotePage = 1;
let invoicePage = 1;
const DOCUMENT_PAGE_SIZE = 25;
let editingQuoteId = null;
let editingQuoteSnapshot = null;
let quotePricingChanged = false;
let quoteToInvoice = null;
let stockOptions = [];
const STOCK_CATALOG_VALUE = '__radis_stock__';
const hasUntouchedQuoteSnapshot = () => Boolean(editingQuoteId && !quotePricingChanged && editingQuoteSnapshot?.inputs && editingQuoteSnapshot?.calculation);
const preserveQuoteCalculation = () => Boolean(editingQuoteId && !quotePricingChanged);
const shouldValidateStockSelections = () => !preserveQuoteCalculation();
const currencyCode = () => hasUntouchedQuoteSnapshot() ? (editingQuoteSnapshot.currency || 'EUR') : (data?.app_settings?.currency || 'EUR');
const localeCode = () => data?.app_settings?.language === 'en' ? 'en-GB' : 'fr-BE';
const fxRate = () => hasUntouchedQuoteSnapshot() ? Number(editingQuoteSnapshot.exchange_rate || editingQuoteSnapshot.inputs?.exchange_rate || 1) : Number(data?.currency_rates?.rates?.[currencyCode()] || (currencyCode()==='EUR' ? 1 : 1));
const personalElectricityRate = () => {
  const rate = data?.app_settings?.electricity_personal_rate_eur_kwh;
  return rate == null || rate === '' ? null : Number(rate) * fxRate();
};
const tigerMaterialVatMultiplier = () => {
  if(data?.app_settings?.tigersystem_material_vat_enabled!==true)return 1;
  const rate=Number(data?.app_settings?.tigersystem_material_vat_rate??21);
  return Number.isFinite(rate)&&rate>=0&&rate<=100?1+rate/100:1;
};
const stockSpoolPricePerKg = spool => Number(spool?.purchase_cost_eur||0)*fxRate()*1000/Math.max(1,Number(spool?.initial_weight_g||1000))*(spool?.external_source==='tigersystem'?tigerMaterialVatMultiplier():1);
const money = (n, currency = currencyCode()) => new Intl.NumberFormat(localeCode(), {style:'currency',currency}).format(Number(n || 0));
const esc = (v) => String(v ?? '');
const localizedAppError = message => {
  if(data?.app_settings?.language!=='en')return message;
  const translations={
    'Historique indisponible.':'History is unavailable.','Historique des devis indisponible.':'Quote history is unavailable.',
    'Historique des factures indisponible.':'Invoice history is unavailable.','Impossible de générer le devis.':'Could not create the quote.',
    'Impossible d’envoyer le devis.':'Could not send the quote.','Impossible de créer la facture.':'Could not create the invoice.',
    'Choisissez le pays de résidence de l’entreprise dans Paramètres avant d’émettre une facture.':'Choose the company country of residence in Settings before issuing an invoice.','Ce devis applique déjà de la TVA. Vérifiez ou recréez-le avant d’émettre une facture sous le régime de franchise.':'This quote already applies VAT. Review or recreate it before issuing an invoice under an exemption scheme.','Le pays et le régime de TVA de l’émetteur ne correspondent pas.':'The seller country and VAT regime do not match.','Choisissez le motif légal qui justifie la TVA à 0 % sur cette facture.':'Choose the legal reason that justifies 0% VAT on this invoice.','Le numéro de TVA du client est requis pour ce traitement.':'The customer VAT number is required for this treatment.','Le numéro de TVA de l’émetteur doit être renseigné dans Paramètres pour ce traitement.':'Enter the issuer VAT number in Settings for this treatment.','Saisissez la mention légale correspondant à l’autre motif (1 à 500 caractères).':'Enter the legal wording for the other reason (1 to 500 characters).','Cette mention n’est pas disponible pour le pays de l’émetteur configuré.':'This wording is unavailable for the configured seller country.',
    'Impossible de mettre à jour la facture.':'Could not update the invoice.','Quotes unavailable.':'Quote list unavailable.',
    'Impossible de charger les bobines du stock.':'Could not load stock spools.','Aucun prix TigerSystem n’est associé à ce produit. Saisissez un prix forcé au kg.':'No TigerSystem product price is available. Enter an override price per kg.',
    'Saisissez un prix forcé au kg pour la bobine TigerSystem sélectionnée.':'Enter an override price per kg for the selected TigerSystem spool.',
    'TigerSystem est injoignable. Vérifiez l’accès Internet du container.':'TigerSystem is unreachable. Check the container’s internet access.','TigerSystem limite temporairement les requêtes. Réessayez dans quelques instants.':'TigerSystem is temporarily rate limiting requests. Try again shortly.','Un service TigerSystem est temporairement indisponible.':'A TigerSystem service is temporarily unavailable.','Connexion TigerSystem refusée. Vérifiez l’adresse e-mail et le mot de passe.':'TigerSystem sign-in was refused. Check the email address and password.','TigerSystem refuse l’accès à cet inventaire. Vérifiez le compte et ses droits de lecture.':'TigerSystem refused access to this inventory. Check the account and its read permissions.','La session TigerSystem a expiré; reconnectez le compte dans les paramètres.':'The TigerSystem session expired; reconnect the account in Settings.','La bobine TigerSystem sélectionnée n’est plus disponible.':'The selected TigerSystem spool is no longer available.','Reconnectez le stock TigerSystem pour modifier ce devis.':'Reconnect TigerSystem stock to edit this quote.',
    'Erreur inconnue':'Unknown error','Erreur de calcul':'Calculation error',
    'Données de calcul invalides.':'Invalid calculation data.','Sélectionnez une machine configurée dans les paramètres.':'Select a printer configured in Settings.',
    'Le taux de change de la devise sélectionnée est invalide.':'The selected currency exchange rate is invalid.',
    'Configurez le tarif électrique personnel dans les paramètres.':'Configure the personal electricity rate in Settings.',
    'Le taux de change de la devise sélectionnée est indisponible.':'The selected currency exchange rate is unavailable.',
    'Choisissez la TVA configurée ou 0 %.':'Choose the configured VAT rate or 0%.','Le tarif électrique sélectionné n’existe plus.':'The selected electricity rate is no longer available.',
    'Saisissez un tarif électrique personnel valide.':'Enter a valid custom electricity rate.','Choisissez un tarif électrique configuré ou un tarif personnel.':'Choose a configured or custom electricity rate.',
    'Le tarif électrique doit être un nombre positif valide.':'The electricity rate must be a valid positive number.','Le taux d’échec est invalide.':'The failure rate is invalid.',
    'Le taux d’échec doit être compris entre 0 et 99 %.':'The failure rate must be between 0 and 99%.','Trop de lignes dans le devis.':'Too many rows in the quote.',
    'Le libellé d’une matière est trop long.':'A material name is too long.','Les champs client et inputs sont requis.':'Customer details and calculation inputs are required.',
    'Un champ du devis dépasse la longueur maximale autorisée.':'A quote field exceeds the maximum length.',
    'L’adresse e-mail du client est invalide.':'The customer email address is invalid.','Données de devis invalides.':'Invalid quote data.',
    'Devis introuvable.':'Quote not found.','Le fichier du devis à modifier est introuvable.':'The quote file to edit could not be found.',
    'Ce devis est lié à une ou plusieurs factures. Supprimez d’abord ces factures.':'This quote is linked to one or more invoices. Delete those invoices first.',
    'Les coordonnées de facturation sont requises.':'Billing details are required.','Le nom légal et l’adresse de facturation du client sont obligatoires.':'The customer’s legal name and billing address are required.',
    'L’adresse e-mail de facturation est invalide.':'The billing email address is invalid.','La date d’échéance est invalide.':'The due date is invalid.',
    'Renseignez le nom légal et l’adresse de l’émetteur dans Paramètres avant d’émettre une facture.':'Enter the seller’s legal name and address in Settings before issuing an invoice.',
    'Renseignez un IBAN complet et valide dans Paramètres avant d’émettre une facture.':'Enter a complete, valid IBAN in Settings before issuing an invoice.'
  };
  return translations[message]||window.radisTranslateAuthError?.(message,'en')||message;
};

function setSourceHealth(text, tone) {
  const translations = {'Initialisation':'Starting','Sources à jour':'Sources current','Actualisation en échec':'Refresh failed','Données à actualiser':'Data needs refresh','Actualisation en cours…':'Refreshing…','Échec de l’actualisation':'Refresh failed','La file Redis est indisponible; actualisation non lancée.':'The Redis queue is unavailable; refresh was not started.','Impossible de suivre l’actualisation.':'Could not check refresh progress.','Tâche introuvable.':'Background task not found.','Tâche introuvable ou expirée.':'Background task not found or expired.'};
  const label=$('app-state');
  if(!label)return;
  label.textContent=data?.app_settings?.language==='en'?(translations[text]||text):text;
  const host=label.closest('.source-health');
  if(host){host.classList.remove('status-loading','status-pending','status-success','status-error');host.classList.add(`status-${tone}`);}
}

function setQuoteStatus(text, bad = false) {
  const status=$('quote-status');
  if(!status)return;
  const translations={'Configurez le tarif électrique personnel dans les paramètres.':'Configure the personal electricity rate in Settings.','Erreur de calcul':'Calculation error','Devis introuvable':'Quote not found','Taux de change indisponible : actualisez les sources BCE avant ce devis.':'Exchange rate unavailable: refresh ECB rates before creating this quote.'};
  status.textContent=data?.app_settings?.language==='en'?(translations[text]||localizedAppError(text)):text;
  status.classList.toggle('quote-status-error',Boolean(bad));
}

function applyLocale(language) {
  const en = language === 'en'; document.documentElement.lang = en ? 'en' : 'fr';
  const map = en ? {'Paramètres':'Settings','Actualiser les tarifs':'Refresh rates','NOUVEAU CALCUL':'NEW QUOTE','Votre estimation':'Your estimate','Les champs bleus sont modifiables. Le total se recalcule automatiquement.':'Blue fields can be edited. Totals update automatically.','État des catalogues':'Catalogue status','Progression et résultat de la dernière actualisation.':'Progress and latest refresh results.','Journal d’actualisation':'Refresh log','Paramètres de l’impression':'Print settings','Choisissez la machine et les caractéristiques du lot.':'Choose a printer and the job details.','Imprimante':'Printer','Nombre de pièces':'Quantity','Durée — heures':'Duration — hours','Minutes en plus':'Extra minutes','Paramètres machine · réglés dans Paramètres':'Printer settings · managed in Settings','Puissance moyenne':'Average power','Prix d’achat':'Purchase price','Durée de vie':'Lifespan','Entretien':'Maintenance','Matières utilisées':'Materials','Marque / catalogue':'Brand / catalogue','Filament / couleur / format':'Filament / color / format','Modèle (g)':'Model (g)','Supports + purge (g)':'Supports + purge (g)','Prix forcé €/kg':'Override price per kg','Tarif €/kg':'Price per kg','Coût':'Cost','Ajouter une matière':'Add material','Choisissez la marque par ligne. Les sources non actualisées gardent leur dernier catalogue valide.':'Choose a brand per row. Unrefreshed sources keep the last valid catalogue.','Électricité et frais':'Electricity and fees','Les paramètres de coût peuvent être ajustés pour chaque estimation.':'Cost settings can be adjusted for each quote.','Région':'Region','Tarif personnel €/kWh':'Custom rate /kWh','Main-d’œuvre (min)':'Labor (min)','Taux d’échec (%)':'Failure rate (%)','Majoration sur coût (%)':'Markup (%)','Autres frais':'Other costs','Nom du frais':'Cost name','Prix (€)':'Price','Quantité':'Quantity','Ajouter un frais':'Add cost','Créer un devis PDF':'Create PDF quote','Les tarifs et les paramètres du calcul seront conservés avec le devis.':'Rates and calculation settings will be saved with the quote.','Nom du client':'Customer name','Validité':'Validity','Description du projet (facultatif)':'Project description (optional)','RÉCAPITULATIF':'SUMMARY','Coût de production':'Production cost','Filament':'Filament','Électricité':'Electricity','Amortissement':'Depreciation','Main-d’œuvre':'Labor','Provision pour échecs':'Failure allowance','Coût total du lot':'Total job cost','Coût par pièce':'Cost per item','Prix de vente HT / pièce':'Sale price excl. VAT / item','Prix de vente TTC / pièce':'Sale price incl. VAT / item','Total TTC du lot':'Job total incl. VAT','Devis enregistrés':'Saved quotes','Historique conservé dans le volume Docker.':'History is stored in the Docker volume.','Rechercher par référence ou nom du client':'Search by reference or customer name','Mes documents':'My documents','Aucun devis enregistré.':'No saved quotes.','Factures':'Invoices','Factures émises à partir des devis, avec suivi des échéances et paiements.':'Invoices issued from quotes, with due date and payment tracking.','Rechercher une facture':'Search invoices','État':'Status','Tous les états':'All statuses','À payer':'Unpaid','En retard':'Overdue','Payées':'Paid','Annulées':'Cancelled','Créer une facture':'Create invoice','La facture reprend les montants du devis sélectionné et reçoit son propre numéro.':'The invoice uses the selected quote amounts and receives its own number.','Nom légal du client':'Customer legal name','E-mail de facturation':'Billing email','N° TVA du client':'Customer VAT number','Date d’échéance':'Due date','Adresse de facturation':'Billing address','Annuler':'Cancel','Émettre la facture':'Issue invoice','Projet par RADIS Laboratory':'Project by RADIS Laboratory','Les tarifs catalogues restent des estimations; vérifiez le prix final auprès du fournisseur.':'Catalogue prices are estimates; verify the final price with the supplier.','Paramètres':'Settings','Actualisation des catalogues':'Refreshing catalogues','Nouveau devis':'New quote','Générer le devis PDF':'Generate PDF quote','Créer et envoyer par e-mail':'Create and email quote','Ajouter un catalogue':'Add catalogue','Vider':'Clear','Tous':'All','Wallonie':'Wallonia','Flandre':'Flanders','Bruxelles':'Brussels','Belgique':'Belgium','Personnel':'Custom','Calculateur impression 3D':'3D Printing Cost Calculator','Compte':'Account','Déconnexion':'Sign out','ARCHIVES':'ARCHIVE','Recherchez, téléchargez, envoyez ou modifiez les devis sauvegardés.':'Search, download, email or edit saved quotes.','SUIVI CLIENT':'CUSTOMER BILLING','Émettez une facture à partir d’un devis, suivez les échéances et les paiements.':'Issue an invoice from a quote and track due dates and payments.','Factures enregistrées':'Saved invoices','Historique, échéances et état des paiements.':'History, due dates and payment status.','Devis à facturer':'Quote to invoice','Créer la facture':'Create invoice'} : {};
  Object.assign(map, {'TVA appliquée':'Applied VAT','TVA par défaut (0 %)':'Default VAT (0%)','Frais enregistrés':'Saved fees','Choisir un frais enregistré…':'Choose a saved fee…','Ajouter le frais':'Add fee','Ajouter un frais personnalisé':'Add custom fee','Main-d’œuvre (min)':'Labor (min)','Tarif configuré dans les paramètres.':'Rate configured in Settings.'});
  Object.assign(map, {'Total HT du lot':'Job total excl. VAT','TVA du lot':'Job VAT'});
  Object.assign(map, {
    'Bobine du stock':'Stock spool','Tarif électrique':'Electricity rate','Chargement de la source…':'Loading source…','1 pièce':'1 item',
    'Envoyer la facture et le lien invité par e-mail après émission':'Email the invoice and guest link after issuing it',
    'E-mail':'Email','facultatif':'optional',
    'Chargement des devis…':'Loading quotes…','Chargement des devis disponibles…':'Loading available quotes…','Chargement des factures…':'Loading invoices…',
    'Laissez vide pour utiliser le prix catalogue ou le prix associé à la bobine dans le stock.':'Leave blank to use the catalogue price or the price associated with the selected stock spool.',
    'Part des impressions qui échouent. Cette provision couvre la matière, l’électricité, l’amortissement et l’entretien consommés par les essais ratés.':'Share of prints that fail. This allowance covers material, electricity, depreciation and maintenance used by failed attempts.',
    'Marge appliquée au coût de production pour calculer le prix de vente hors TVA.':'Margin applied to production cost to calculate the sale price before VAT.',
    'Description qui figurera sur le devis':'Description shown on the quote','Référence du devis ou nom du client':'Quote reference or customer name',
    'Numéro, devis, client, e-mail ou TVA':'Number, quote, customer, email or VAT','Pagination des devis':'Quote pagination','Pagination des factures':'Invoice pagination',
    'Erreur inconnue':'Unknown error','Historique indisponible.':'History is unavailable.'
  });
  Object.assign(map, {'Facultatif. Sans adresse, le devis sera créé sans envoi par e-mail.':'Optional. If no email address is provided, the quote will be created without being emailed.'});
  Object.assign(map, {'Motif justifiant la TVA à 0 %':'Reason for 0% VAT','Mention légale personnalisée':'Custom legal wording','N° TVA du client (si requis)':'Customer VAT number (if required)','Choisir un motif…':'Choose a reason…','Mention TVA':'VAT note','Autoliquidation — TVA due par le client':'Reverse charge — customer accounts for VAT','Autre motif d’exonération — saisir la mention applicable':'Other exemption — enter the applicable legal wording'});
  const reverse = Object.fromEntries(Object.entries(map).map(([fr,enText])=>[enText,fr]));
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while(walker.nextNode()) { const node=walker.currentNode; if(node.__frText===undefined)node.__frText=node.nodeValue; const value=node.__frText.trim(); const translated=en?map[value]:value; if(en&&translated)node.nodeValue=node.__frText.replace(value,translated);else if(!en)node.nodeValue=node.__frText; }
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
  document.querySelectorAll('input,textarea').forEach(node=>{if(node.placeholder==='Nom ou société')node.placeholder=en?'Name or company':'Nom ou société';});
  const manualRateLabel=$('manual-rate')?.closest('label');if(manualRateLabel?.firstChild)manualRateLabel.firstChild.nodeValue=`${en?'Personal rate':'Tarif personnel'} (${currencyCode()}/kWh)`;
  const materialHeaders=document.querySelectorAll('.material-card thead th');
  if(materialHeaders[5]?.firstChild)materialHeaders[5].firstChild.nodeValue=`${en?'Override price':'Prix forcé'} (${currencyCode()}/kg) `;
  if(materialHeaders[6])materialHeaders[6].textContent=`${en?'Rate':'Tarif'} (${currencyCode()}/kg)`;
  if ($('invoice-search')) $('invoice-search').placeholder = en ? 'Number, quote, customer, email or VAT' : 'Numéro, devis, client, e-mail ou TVA';
  if(data?.app_settings?.default_validity==='30 jours'&&$('quote-validity'))$('quote-validity').value=en?'30 days':'30 jours';
  if(en&&$('quote-title-text')&&$('quote-title-text').textContent==='Créer un devis PDF')$('quote-title-text').textContent='Create PDF quote';
  if (data && currencyCode() !== 'EUR') { const suffixes=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT); while(suffixes.nextNode()){const node=suffixes.currentNode;node.nodeValue=node.nodeValue.replaceAll('€',currencyCode());} }
  updateVatSelector();refreshFeeTemplateOptions();updateLaborRateLabel();
}

function updateLaborRateLabel(){
  const label=$('labor-rate-label');if(!label?.firstChild)return;
  const en=data?.app_settings?.language==='en',currency=currencyCode();
  label.firstChild.nodeValue=`${en?'Labor rate':'Main-d’œuvre'} (${currency}/h) `;
  const note=label.querySelector('small');if(note)note.textContent=en?'Rate managed in Settings.':'Tarif défini dans les paramètres.';
}
function updateVatSelector(){
  const select=$('vat');if(!select)return;
  const en=data?.app_settings?.language==='en';
  const vatRegime=data?.app_settings?.vat_regime||'standard';
  const franchise=vatRegime==='be_small_business'||vatRegime==='fr_franchise_base';
  const percent=Number(data?.app_settings?.default_vat??0).toLocaleString(localeCode(),{maximumFractionDigits:2});
  const defaultOption=select.querySelector('option[value="default"]');if(defaultOption)defaultOption.textContent=franchise?(vatRegime==='be_small_business'?(en?'Belgian small-business exemption (0%)':'Franchise belge des petites entreprises (0 %)'):(en?'French VAT exemption scheme (0%)':'Franchise en base française (0 %)')):(en?`Default VAT (${percent}%)`:`TVA par défaut (${percent} %)`);
  const zeroOption=select.querySelector('option[value="zero"]');if(zeroOption)zeroOption.textContent=en?'0%':'0 %';
  const savedOption=select.querySelector('option[data-saved-vat]');
  if(savedOption)savedOption.textContent=en?`Saved quote VAT (${savedOption.dataset.rate}%)`:`TVA du devis (${savedOption.dataset.rate} %)`;
  select.disabled=franchise;
}
function refreshFeeTemplateOptions(){
  const select=$('fee-template-select');if(!select)return;
  const en=data?.app_settings?.language==='en',selected=select.value;
  select.replaceChildren(new Option(en?'Choose a saved fee…':'Choisir un frais enregistré…',''));
  for(const [index,fee] of (data?.app_settings?.custom_fee_templates||[]).entries()){
    select.add(new Option(`${fee.name} · ${money(Number(fee.price_eur||0)*fxRate())}`,String(index)));
  }
  if([...select.options].some(option=>option.value===selected))select.value=selected;
  const button=$('add-fee-template');if(button)button.disabled=!select.value;
}
function applyQuoteDefaults(){
  if(!data)return;
  $('labor-rate').value=Number(data.app_settings?.default_labor_eur_h??0)*fxRate();
  $('failure').value=data.app_settings?.default_failure_rate??0;
  $('vat').value='default';
  updateVatSelector();updateLaborRateLabel();
}
function setVatFromSavedQuote(inputs){
  const select=$('vat');if(!select)return;
  select.querySelector('option[data-saved-vat]')?.remove();
  const defaultPercent=Number(data?.app_settings?.default_vat??0);
  if(inputs.vat_rate==null){select.value=inputs.vat_choice==='zero'?'zero':'default';return;}
  const savedRate=Number(inputs.vat_rate);
  const rate=Number.isFinite(savedRate)?savedRate:defaultPercent/100,ratePercent=rate*100;
  if(inputs.vat_choice==='zero'||rate===0){select.value='zero';return;}
  const option=document.createElement('option');option.value='saved';option.disabled=true;option.dataset.savedVat='true';option.dataset.rate=String(rate);
  const displayRate=Number(ratePercent.toFixed(2));
  option.textContent=data?.app_settings?.language==='en'?`Saved quote VAT (${displayRate}%)`:`TVA du devis (${displayRate} %)`;
  select.append(option);select.value='saved';
}
function selectedVatRate(){
  const select=$('vat');
  if(['be_small_business','fr_franchise_base'].includes(data?.app_settings?.vat_regime))return 0;
  if(select.value==='zero')return 0;
  if(select.value==='saved')return Number(select.selectedOptions[0]?.dataset.rate||0);
  return Number(data?.app_settings?.default_vat??0)/100;
}

function fillMachines() {
  const select = $('machine');
  select.replaceChildren();
  const machines = data.machines || {};
  if (!Object.keys(machines).length) {
    select.add(new Option(data.app_settings?.language === 'en' ? 'Configure a printer in Settings first' : 'Configurez une machine dans Paramètres', ''));
  }
  for (const [name] of Object.entries(machines)) {
    const option = document.createElement('option'); option.value = name; option.textContent = name; select.append(option);
  }
  setMachineValues();
}

function setMachineValues() {
  const machine = data.machines[$('machine').value] || {};
  $('machine-power').textContent = machine.power_w ?? '—';
  $('machine-purchase').textContent = machine.purchase_eur == null ? '—' : money(machine.purchase_eur * fxRate());
  $('machine-life').textContent = machine.life_hours ?? '—';
  $('machine-maintenance').textContent = machine.maintenance_eur_h == null ? '—' : money(machine.maintenance_eur_h * fxRate());
}

function fillRegions() {
  const select = $('region'); const current = select.value; select.replaceChildren();
  const english = data.app_settings?.language === 'en';
  const translated = {Wallonie:'Wallonia', Belgique:'Belgium', Flandre:'Flanders', Bruxelles:'Brussels', Personnel:'Custom'};
  const rates = data.electricity?.rates || {};
  const regions = Object.keys(rates).filter(name => Number.isFinite(Number(rates[name])) && Number(rates[name]) >= 0);
  for (const name of regions) {
    const option = document.createElement('option'); option.value = name; option.textContent = english ? translated[name] : name; select.append(option);
  }
  for (const tariff of data.manual_tariffs || []) {
    const option = document.createElement('option'); option.value = `tariff:${tariff.id}`; option.textContent = `${tariff.country} — ${tariff.region}`; select.append(option);
  }
  select.add(new Option(english ? 'Custom' : 'Personnel', 'Personnel'));
  const available = [...select.options].map(option => option.value);
  const preferred = current && available.includes(current) ? current : data.app_settings?.electricity_default_region;
  select.value = preferred && available.includes(preferred) ? preferred : regions[0] || (data.manual_tariffs?.length ? `tariff:${data.manual_tariffs[0].id}` : 'Personnel');
  if (select.value === 'Personnel' && !editingQuoteId) $('manual-rate').value = personalElectricityRate() ?? '';
}

function sortedCatalog() {
  return [...(data.catalog || [])].sort((a,b) => `${a.material} ${a.color} ${a.format}`.localeCompare(`${b.material} ${b.color} ${b.format}`, 'fr'));
}
function brandFor(product) {
  if (product?.brand) return product.brand;
  const source = (data.catalog_sources || []).find(item => item.id === product?.source_id);
  if (source?.brand) return source.brand;
  if (source?.name) return source.name.replace(/\s+(?:EU|Europe|Belgique)$/i, '');
  return String(product?.source || 'Catalogue').replace(/\s+\/.*$/, '').replace(/\s+(?:EU|Europe)$/i, '');
}
function catalogBrands() {
  const brands = new Set((data.catalog_sources || []).filter(source => source.enabled !== false).map(source => source.brand || source.name.replace(/\s+(?:EU|Europe|Belgique)$/i, '')));
  for (const product of data.catalog || []) brands.add(brandFor(product));
  brands.delete(''); brands.delete('Catalogue');
  return [...brands].sort((a,b) => a.localeCompare(b, 'fr'));
}
function productLabel(product) {
  const format=product.format||'';
  const localizedFormat=data?.app_settings?.language==='en'?({Bobine:'Spool',Recharge:'Refill','Format non précisé':'Unspecified format'}[format]||format):format;
  return `${product.material} · ${product.color} · ${localizedFormat} · ${product.sku || product.key}`;
}
function stockSpoolLabel(spool) {
  const en = data?.app_settings?.language === 'en';
  const weight = new Intl.NumberFormat(localeCode(), {maximumFractionDigits:0}).format(Number(spool.remaining_weight_g || 0));
  const lot = spool.lot_code || spool.id?.slice(0, 6) || '';
  return [spool.brand || (en ? 'Stock' : 'Stock'), spool.material, spool.color, `${weight} g ${en ? 'remaining' : 'restants'}`, lot ? `${en ? 'Lot' : 'Lot'} ${lot}` : '', spool.location]
    .filter(Boolean).join(' · ');
}
function updateTigerPriceRequirement(row,spool){
  const input=row?.querySelector('.material-override_price');if(!input)return;
  const required=spool?.external_source==='tigersystem'&&spool.purchase_cost_eur==null;
  input.required=required;
  if(required){input.placeholder=data.app_settings.language==='en'?'Required: price/kg':'Obligatoire : prix/kg';input.title=data.app_settings.language==='en'?'TigerSystem has no product price for this spool. Enter a price per kg; the external stock remains read-only.':'Aucun prix produit TigerSystem pour cette bobine. Saisissez un prix au kg; le stock externe reste en lecture seule.';}
  else{input.placeholder='';input.title=data.app_settings.language==='en'?'Override price per kg; leave blank to use the catalogue or stock price.':'Prix personnalisé par kg; vide = prix catalogue ou prix du stock.';}
}

function currentMaterials() {
  return [...document.querySelectorAll('#materials-body tr')].map(row => ({
    brand: row.querySelector('.brand-select')?.value || '', product: row.querySelector('.product-select')?.value || '',
    catalog_source: row.querySelector('.brand-select')?.value === STOCK_CATALOG_VALUE ? 'stock' : 'catalog',
    model: row.querySelector('.material-model_g')?.value || '', support: row.querySelector('.material-support_g')?.value || '',
    override: row.querySelector('.material-override_price')?.value || '', stock_id:row.querySelector('.stock-filament-select')?.value||'',
    archived_tiger: row.dataset.archivedTigerSpool === 'true',
    archived_tiger_label: row.dataset.archivedTigerLabel || ''
  }));
}
function isQuotePricingEditor(target) {
  return Boolean(target?.matches?.('.fee-price,.fee-quantity,.material-model_g,.material-support_g,.material-override_price,.product-select,.brand-select,.stock-filament-select'));
}
function refreshPricingCurrencyLabels() {
  const en = data?.app_settings?.language === 'en';
  const currency = currencyCode();
  const manualRateLabel = $('manual-rate')?.closest('label');
  if (manualRateLabel?.firstChild) manualRateLabel.firstChild.nodeValue = `${en ? 'Personal rate' : 'Tarif personnel'} (${currency}/kWh)`;
  const materialHeaders = document.querySelectorAll('.material-card thead th');
  if (materialHeaders[5]?.firstChild) materialHeaders[5].firstChild.nodeValue = `${en ? 'Override price' : 'Prix forcé'} (${currency}/kg) `;
  if (materialHeaders[6]) materialHeaders[6].textContent = `${en ? 'Rate' : 'Tarif'} (${currency}/kg)`;
  document.querySelectorAll('.machine-readonly-grid b').forEach(value => {
    if (value.nextSibling?.nodeType === Node.TEXT_NODE) value.nextSibling.nodeValue = value.nextSibling.nodeValue.replace(/€/g, currency);
  });
  const feePriceHeader = $('fee-price-header');
  if (feePriceHeader) feePriceHeader.textContent = `${en ? 'Price' : 'Prix'} (${currency})`;
  updateLaborRateLabel();
  refreshFeeTemplateOptions();
}
function markQuotePricingChanged() {
  if (!editingQuoteId || quotePricingChanged) return;
  const savedRate = Number(editingQuoteSnapshot?.exchange_rate || editingQuoteSnapshot?.inputs?.exchange_rate || 1);
  const currentRate = Number(data?.currency_rates?.rates?.[data?.app_settings?.currency] || (data?.app_settings?.currency === 'EUR' ? 1 : savedRate));
  const conversion = Number.isFinite(currentRate / savedRate) && savedRate > 0 ? currentRate / savedRate : 1;
  quotePricingChanged = true;
  if (conversion !== 1) {
    document.querySelectorAll('#materials-body .material-override_price,#fees-body .fee-price').forEach(input => {
      if (input.value !== '' && Number.isFinite(Number(input.value))) input.value = String(Number(input.value) * conversion);
    });
  }
  refreshPricingCurrencyLabels();
  if ($('machine')) setMachineValues();
  if ($('labor-rate')) $('labor-rate').value = Number(data?.app_settings?.default_labor_eur_h ?? 0) * fxRate();
  if ($('region')?.value === 'Personnel' && $('manual-rate')) $('manual-rate').value = personalElectricityRate() ?? '';
}
function fillMaterials(rows = null, appendOnly = false) {
  const previous = rows || currentMaterials();
  if (!previous.length && !$('materials-body').children.length) previous.push({});
  const body = $('materials-body');
  const appendRows=appendOnly&&previous.length===body.children.length+1;
  const firstNewRow=appendRows?body.children.length:0;
  if(!appendRows)body.replaceChildren();
  const catalog = sortedCatalog();
  const brands = catalogBrands();
  for (let i = firstNewRow; i < previous.length; i++) {
    const tr = document.createElement('tr');
    const archivedTiger = previous[i].archived_tiger === true;
    tr.dataset.archivedTigerSpool = archivedTiger ? 'true' : 'false';
    tr.dataset.archivedTigerLabel = previous[i].archived_tiger_label || '';
    tr.dataset.archivedTigerPriceEdited = 'false';
    const brandCell = document.createElement('td');
    const brandSelect = document.createElement('select'); brandSelect.className = 'brand-select'; brandSelect.dataset.row = i;
    const all = document.createElement('option'); all.value = ''; all.textContent = data.app_settings.language === 'en' ? 'All' : 'Tous'; brandSelect.append(all);
    const stockBrand = document.createElement('option'); stockBrand.value = STOCK_CATALOG_VALUE; stockBrand.textContent = stockOptions.some(item=>item.external_source==='tigersystem') ? (data.app_settings.language==='en'?'TigerSystem stock (read-only)':'Stock TigerSystem (lecture seule)') : (data.app_settings.language === 'en' ? 'Saved stock' : 'Stock enregistré'); brandSelect.append(stockBrand);
    for (const brand of brands) { const option = document.createElement('option'); option.value = brand; option.textContent = brand; brandSelect.append(option); }
    const previousSpool = stockOptions.find(item => item.id === previous[i].stock_id);
    const previousProduct = catalog.find(item => item.key === previous[i].product)
      || catalog.find(item => productLabel(item) === previous[i].product && (!previous[i].brand || brandFor(item) === previous[i].brand));
    const stockSource = previous[i].catalog_source === 'stock' || previous[i].brand === STOCK_CATALOG_VALUE;
    brandSelect.value = stockSource ? STOCK_CATALOG_VALUE : (previous[i].brand || (previousProduct ? brandFor(previousProduct) : ''));
    brandCell.append(brandSelect); tr.append(brandCell);
    const productCell = document.createElement('td');
    const listId = `filament-options-${i}`;
    let datalist = $(listId);
    if (!datalist) { datalist = document.createElement('datalist'); datalist.id = listId; document.body.append(datalist); }
    datalist.replaceChildren();
    if (brandSelect.value === STOCK_CATALOG_VALUE) {
      for (const spool of stockOptions) {
        const option = document.createElement('option'); option.value = stockSpoolLabel(spool);
        const priceLabel=spool.purchase_cost_eur==null?(data.app_settings.language==='en'?'Enter price/kg':'Saisir prix/kg'):`${money(stockSpoolPricePerKg(spool))}/kg`;
        option.label = `${priceLabel} · ${Number(spool.remaining_weight_g || 0).toFixed(0)} g`;
        datalist.append(option);
      }
    } else {
      const filteredCatalog = brandSelect.value ? catalog.filter(item => brandFor(item) === brandSelect.value) : catalog;
      for (const product of filteredCatalog) {
        const option = document.createElement('option'); option.value = productLabel(product);
        option.label = `${product.product || product.material} · ${product.available ? money(product.price_eur * fxRate()) : (data.app_settings.language === 'en' ? 'unavailable' : 'indisponible')}`;
        datalist.append(option);
      }
    }
    const select = document.createElement('input'); select.type='text'; select.setAttribute('list',listId); select.className = 'product-select'; select.dataset.row = i;
    select.placeholder = data.app_settings.language==='en'?'Search or enter a material…':'Rechercher ou saisir une matière…';
    select.value = brandSelect.value === STOCK_CATALOG_VALUE ? (previousSpool ? stockSpoolLabel(previousSpool) : previous[i].product) : (previousProduct ? productLabel(previousProduct) : previous[i].product);
    const entry = document.createElement('div'); entry.className = 'material-entry';
    entry.append(select);
    const clear = document.createElement('button'); clear.type = 'button'; clear.className = 'material-clear';
    clear.textContent = data.app_settings.language==='en'?'Clear':'Vider'; clear.title = `${data.app_settings.language==='en'?'Clear row':'Vider la ligne'} ${i + 1}`; clear.setAttribute('aria-label', `${data.app_settings.language==='en'?'Clear material in row':'Vider la matière de la ligne'} ${i + 1}`);
    clear.addEventListener('click', () => {
      markQuotePricingChanged();
      const updated = currentMaterials(); updated[i] = {brand:'', product:'', model:'', support:'', override:'',stock_id:''};
      fillMaterials(updated);
      scheduleCalculation();
    });
    entry.append(clear); productCell.append(entry);
    brandSelect.addEventListener('change', () => {
      const updated = currentMaterials();
      if (brandSelect.value === STOCK_CATALOG_VALUE) {
        const spool = stockOptions.find(item => item.id === updated[i].stock_id);
        updated[i].catalog_source = 'stock';
        updated[i].product = spool ? stockSpoolLabel(spool) : '';
        updated[i].override = '';
      } else {
        const selected = catalog.find(item => productLabel(item) === updated[i].product);
        if (selected && brandSelect.value && brandFor(selected) !== brandSelect.value) updated[i].product = '';
        updated[i].brand = brandSelect.value;
        updated[i].catalog_source = 'catalog';
        updated[i].archived_tiger = false; updated[i].archived_tiger_label = '';
        if (stockSource) { updated[i].product = ''; updated[i].stock_id = ''; updated[i].override = ''; }
      }
      fillMaterials(updated); scheduleCalculation();
    });
    const stockCell=document.createElement('td');const stockSelect=document.createElement('select');stockSelect.className='stock-filament-select';
    const noStock=document.createElement('option');noStock.value='';noStock.textContent=data.app_settings.language==='en'?'No stock spool':'Aucune bobine';stockSelect.append(noStock);
    for(const spool of stockOptions){const option=document.createElement('option');option.value=spool.id;option.textContent=stockSpoolLabel(spool);stockSelect.append(option);}
    stockSelect.value=previous[i].stock_id||'';stockCell.append(stockSelect);
    if (archivedTiger && !previous[i].stock_id) {
      const archiveNote=document.createElement('small');
      archiveNote.textContent=data.app_settings.language==='en'
        ?'Saved TigerSystem spool snapshot. Reselect it or enter a manual price to recalculate.'
        :'Instantané de bobine TigerSystem. Sélectionnez-la à nouveau ou saisissez un prix manuel pour recalculer.';
      stockCell.append(archiveNote);
    }
    select.addEventListener('change', () => {
      if (brandSelect.value === STOCK_CATALOG_VALUE) {
        const selected = stockOptions.find(spool => stockSpoolLabel(spool) === select.value);
        stockSelect.value = selected?.id || '';
        if (selected) {
          select.value = stockSpoolLabel(selected);
          tr.dataset.archivedTigerSpool='false';tr.dataset.archivedTigerLabel='';
        }
        updateTigerPriceRequirement(tr,selected);
      }
      scheduleCalculation();
    });
    stockSelect.addEventListener('change', () => {
      if (stockSelect.value) {
        const selected = stockOptions.find(spool => spool.id === stockSelect.value);
        brandSelect.value = STOCK_CATALOG_VALUE;
        select.value = selected ? stockSpoolLabel(selected) : '';
        tr.dataset.archivedTigerSpool='false';tr.dataset.archivedTigerLabel='';
        const updated = currentMaterials(); updated[i].override = '';
        updated[i].archived_tiger=false;updated[i].archived_tiger_label='';
        fillMaterials(updated);
      } else if (brandSelect.value === STOCK_CATALOG_VALUE) {
        select.value = '';
        updateTigerPriceRequirement(tr,null);
      }
      scheduleCalculation();
    });
    const inputs = [
      ['model_g', 'number', '0', '0.1'], ['support_g', 'number', '0', '0.1'], ['override_price', 'number', '', '0.01']
    ];
    tr.append(productCell,stockCell);
    for (const [name,type,placeholder,step] of inputs) {
      const td = document.createElement('td'); const input = document.createElement('input');
      input.type = type; input.min = '0'; input.step = step; input.placeholder = placeholder; input.className = `material-${name}`; input.dataset.row = i;
      if (name === 'override_price') input.title = data.app_settings.language==='en'?'Override price per kg; leave blank to use the catalogue or stock price.':'Prix personnalisé par kg; vide = prix catalogue ou prix du stock.';
      input.value = name === 'model_g' ? previous[i].model : name === 'support_g' ? previous[i].support : previous[i].override;
      td.append(input); tr.append(td);if(name==='override_price')updateTigerPriceRequirement(tr,previousSpool);
    }
    for (const cls of ['catalog-price','row-cost']) { const td=document.createElement('td'); td.className=cls; td.dataset.row=i; td.textContent='—'; tr.append(td); }
    const action = document.createElement('td'); const remove = document.createElement('button'); remove.type='button'; remove.className='row-remove'; remove.textContent='×'; remove.title=data.app_settings.language==='en'?`Remove material row ${i+1}`:`Supprimer la ligne ${i+1}`;
    remove.addEventListener('click', () => { markQuotePricingChanged(); const updated=currentMaterials(); updated.splice(i,1); fillMaterials(updated); scheduleCalculation(); }); action.append(remove); tr.append(action);
    body.append(tr);
  }
  body.oninput = event => {
    if (event.target.matches('.material-override_price') && event.target.closest('tr')?.dataset.archivedTigerSpool === 'true') {
      const row=event.target.closest('tr');
      row.dataset.archivedTigerPriceEdited='true';
      quotePricingChanged=true;
    } else if (isQuotePricingEditor(event.target) && !event.target.matches('.fee-price,.material-override_price')) markQuotePricingChanged();
    scheduleCalculation(event);
  };
  body.onchange = event => { if (isQuotePricingEditor(event.target)) markQuotePricingChanged(); scheduleCalculation(event); };
}

function currentFees() {
  return [...document.querySelectorAll('#fees-body tr')].map(row => ({name:row.querySelector('.fee-name').value, description:row.dataset.description||'', price:row.querySelector('.fee-price').value, quantity:row.querySelector('.fee-quantity').value}));
}
function renderFees(rows = null) {
  const fees = rows || currentFees();
  if (!fees.length && !$('fees-body').children.length) fees.push({name:'', price:'', quantity:'1'});
  const priceHeader=$('fee-price-header');if(priceHeader)priceHeader.textContent=`${data.app_settings.language==='en'?'Price':'Prix'} (${currencyCode()})`;
  const body=$('fees-body'); body.replaceChildren();
  fees.forEach((fee,i) => {
    const row=document.createElement('tr');
    row.dataset.description=String(fee.description||'');
    for (const [cls,value,type,step] of [['fee-name',fee.name||'','text',''],['fee-price',fee.price??'','number','0.01'],['fee-quantity',fee.quantity??'1','number','1']]) {
      const td=document.createElement('td'); const input=document.createElement('input'); input.className=cls; input.value=value; input.type=type;
      if(type==='number'){input.min='0';input.step=step;} if(cls==='fee-name'){input.placeholder=data.app_settings.language==='en'?'Packaging, shipping…':'Emballage, livraison…';input.maxLength=200;} td.append(input); row.append(td);
    }
    const action=document.createElement('td'); const remove=document.createElement('button'); remove.type='button'; remove.className='row-remove'; remove.textContent='×'; remove.title=data.app_settings.language==='en'?'Remove this fee':'Supprimer ce frais';
    remove.onclick=()=>{markQuotePricingChanged();const updated=currentFees();updated.splice(i,1);renderFees(updated);scheduleCalculation();}; action.append(remove);row.append(action);body.append(row);
  });
  body.oninput=event=>{if(isQuotePricingEditor(event.target)&&!event.target.matches('.fee-price'))markQuotePricingChanged();scheduleCalculation(event);}; body.onchange=event=>{if(isQuotePricingEditor(event.target))markQuotePricingChanged();scheduleCalculation(event);};
}

function payload() {
  const machineName = $('machine').value;
  const machine = data.machines[machineName] || {};
  const selectedRegion = $('region').value;
  const rates = data.electricity?.rates || {};
  const tariff = selectedRegion.startsWith('tariff:') ? (data.manual_tariffs || []).find(item => `tariff:${item.id}` === selectedRegion) : null;
  const rate = selectedRegion === 'Personnel' ? personalElectricityRate() : tariff ? Number(tariff.price_eur_kwh) * fxRate() : (Object.hasOwn(rates, selectedRegion) ? Number(rates[selectedRegion]) * fxRate() : null);
  const materials = [];
  for (const row of document.querySelectorAll('#materials-body tr')) {
    const label = row.querySelector('.product-select').value;
    const selectedBrand = row.querySelector('.brand-select').value;
    const stockCatalogSelected = selectedBrand === STOCK_CATALOG_VALUE;
    const product = stockCatalogSelected ? null : ((data.catalog || []).find(item => productLabel(item) === label && (!selectedBrand || brandFor(item) === selectedBrand)) || (data.catalog || []).find(item => item.key === label));
    const grams = Number(row.querySelector('.material-model_g').value || 0);
    const supports = Number(row.querySelector('.material-support_g').value || 0);
    const override = row.querySelector('.material-override_price').value;
    const stockId=row.querySelector('.stock-filament-select')?.value||'';const spool=stockOptions.find(item=>item.id===stockId);
    const missingTigerPrice=Boolean(spool?.external_source==='tigersystem'&&spool.purchase_cost_eur==null&&override==='');
    const price = override !== '' ? Number(override) : (spool && spool.purchase_cost_eur!=null ? stockSpoolPricePerKg(spool) : product ? Number(product.price_eur || 0) * fxRate() * 1000 / Math.max(1, Number(product.weight_g || 1000)) : 0);
    const archivedTiger=row.dataset.archivedTigerSpool==='true';
    const stockLabel=spool?`${spool.brand?spool.brand+' · ':''}${spool.material}${spool.color?' · '+spool.color:''}${spool.sku?' · '+spool.sku:''}`:(archivedTiger?row.dataset.archivedTigerLabel||'':'');
    if (label || grams || supports || stockId) materials.push({product: product?.product || (stockCatalogSelected && spool ? spool.material : '') || label || spool?.material || 'Filament', product_key: product?.key || '', brand: product ? brandFor(product) : spool?.brand||(stockCatalogSelected?'Stock':selectedBrand), sku: product?.sku || spool?.sku||'', color: product?.color || spool?.color||'', format: product?.format || (archivedTiger?'TigerSystem':''), catalog_source:stockCatalogSelected?'stock':(product?'catalog':'custom'), model_g: grams, support_g: supports, price_eur_kg: price, price_is_manual:Boolean((spool?.external_source==='tigersystem'&&override!=='')||(archivedTiger&&row.dataset.archivedTigerPriceEdited==='true'&&override!=='')), stock_filament_id:stockId, stock_label:stockLabel});
    const priceCell = row.querySelector('.catalog-price');
    const costCell = row.querySelector('.row-cost');
    if (priceCell) priceCell.textContent = missingTigerPrice?(data.app_settings.language==='en'?'Enter price':'Prix à saisir'):label ? `${money(price)}/kg` : '—';
    if (costCell) costCell.textContent = missingTigerPrice?'—':label || grams || supports ? money((grams + supports) * price / 1000) : '—';
  }
  const other_fees = currentFees().filter(fee => fee.name.trim() || Number(fee.price)>0).map(fee=>({name:fee.name.trim(),description:fee.description,price_eur:Number(fee.price||0),quantity:Number(fee.quantity||1)}));
  const inputMachine = {...machine, purchase_eur:Number(machine.purchase_eur||0)*fxRate(), maintenance_eur_h:Number(machine.maintenance_eur_h||0)*fxRate()};
  return {
    machine:inputMachine, machine_name: machineName, quantity: Number($('quantity').value || 1), hours: Number($('hours').value || 0), minutes: Number($('minutes').value || 0),
    electricity_rate: rate, region: tariff ? `${tariff.country} — ${tariff.region}` : selectedRegion, tariff_id: tariff?.id || '', materials, labor_minutes: Number($('labor-minutes').value || 0), labor_eur_h: Number($('labor-rate').value || 0),
    other_fees, failure_rate: Number($('failure').value || 0) / 100, markup_rate: Number($('markup').value || 0) / 100,
    vat_rate:selectedVatRate(),vat_choice:$('vat').value, currency:currencyCode(), exchange_rate:fxRate(), language:data.app_settings.language||'fr'
  };
}

function paintCalculation(result, inputs, currency = currencyCode()) {
  const english = data.app_settings.language === 'en';
  latestCalculation = result;
  for (const [id,key] of Object.entries({material:'material',electricity:'electricity',depreciation:'depreciation',maintenance:'maintenance',labor:'labor',other:'other',failure:'failure',total:'total',unit:'cost_each'})) $(id.startsWith('cost-') ? id : `cost-${id}`).textContent = money(result[key], currency);
  $('sale-ht').textContent = money(result.sale_ht_each, currency); $('sale-ht-total').textContent = money(result.sale_ht_total, currency); $('sale-vat-total').textContent = money(result.sale_vat_total, currency); $('sale-ttc').textContent = money(result.sale_ttc_each, currency); $('sale-lot').textContent = money(result.sale_ttc_total, currency);
  $('material-total').textContent = `${new Intl.NumberFormat(localeCode()).format(result.material_grams)} g · ${money(result.material, currency)}`;
  $('summary-quantity').textContent = `${inputs.quantity} ${english ? (inputs.quantity === 1 ? 'item' : 'items') : (inputs.quantity > 1 ? 'pièces' : 'pièce')}`;
  const region = inputs.region === 'Personnel' ? (english ? 'Custom rate' : 'Tarif personnel') : english ? ({Wallonie:'Wallonia',Belgique:'Belgium',Flandre:'Flanders',Bruxelles:'Brussels'}[inputs.region] || inputs.region) : inputs.region;
  $('rate-note').textContent = `${region} · ${Number(inputs.electricity_rate).toFixed(3)} ${currency}/kWh`;
  const electricity = data.electricity || {};
  $('rate-source').textContent = electricity.status === 'ok'
    ? `${electricity.period || ''} · ${english ? 'CREG incl. tax' : 'CREG TTC'}`
    : (english ? 'No electricity rate configured' : 'Aucun tarif électrique configuré');
}

async function calculateNow() {
  if (!data) return;
  if (hasUntouchedQuoteSnapshot()) {
    // Keep the historical calculation visible until a pricing control changes.
    // Client details and the project description do not dirty this snapshot.
    payload();
    paintCalculation(editingQuoteSnapshot.calculation, editingQuoteSnapshot.inputs, editingQuoteSnapshot.currency || 'EUR');
    return;
  }
  if (!Object.keys(data.machines || {}).length) {
    setQuoteStatus(data.app_settings.language === 'en' ? 'Add a printer in Settings before calculating.' : 'Ajoutez une machine dans Paramètres avant de calculer.', true);
    return;
  }
  if (currencyCode() !== 'EUR' && !data.currency_rates?.rates?.[currencyCode()]) { setQuoteStatus('Taux de change indisponible : actualisez les sources BCE avant ce devis.', true); return; }
  const inputs = payload();
  if (inputs.region === 'Personnel' && inputs.electricity_rate === null) { setQuoteStatus(data.app_settings.language === 'en' ? 'Configure the personal electricity rate in Settings.' : 'Configurez le tarif électrique personnel dans les paramètres.', true); return; }
  try {
    const response = await fetch('/api/calculate', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(inputs)});
    if (!response.ok) throw new Error('calcul indisponible');
    paintCalculation(await response.json(), inputs);
  } catch { setQuoteStatus('Erreur de calcul', true); }
}
function scheduleCalculation() { clearTimeout(timer); timer = setTimeout(calculateNow, 180); }

function paintFreshness() {
  const english = data.app_settings.language === 'en';
  const cat = data.catalog_sync || {}; const elec = data.electricity || {};
  const dates = [cat.fetched_at && `${english?'Catalogues':'Catalogues'} ${window.radisFormatDate?window.radisFormatDate(cat.fetched_at,{dateStyle:'short'}):new Date(cat.fetched_at).toLocaleDateString(localeCode())}`, elec.fetched_at && `CREG ${window.radisFormatDate?window.radisFormatDate(elec.fetched_at,{dateStyle:'short'}):new Date(elec.fetched_at).toLocaleDateString(localeCode())}`].filter(Boolean);
  $('freshness').textContent = dates.length ? dates.join(' · ') : (english?'No price data loaded':'Aucun tarif chargé');
  const warnings = [];
  const catalogFailed = Boolean(cat.last_error) || Object.values(cat.sources || {}).some(source=>source.status==='error');
  if (!(data.catalog || []).length && !catalogFailed) warnings.push(english?'No filament prices are loaded. Refresh a catalogue or enter a custom price.':'Aucun prix de filament n’est chargé. Actualisez un catalogue ou saisissez un prix personnalisé.');
  if (elec.status !== 'ok' || !Object.keys(elec.rates || {}).length) warnings.push(english?'No electricity price is loaded. Refresh the source or enter a custom rate.':'Aucun tarif électrique n’est chargé. Actualisez la source ou saisissez un tarif personnel.');
  if (elec.last_error) warnings.push(`${english?'Latest CREG refresh failed':'Échec de la dernière actualisation CREG'} : ${elec.last_error}`);
  const warn = $('data-warning'); warn.classList.toggle('hidden', !warnings.length); warn.textContent = warnings.join(' ');
  const refreshing=Boolean(cat.is_refreshing)||Object.values(cat.sources||{}).some(source=>['loading','pending'].includes(source.status));
  const failed=Boolean(cat.last_error||elec.last_error)||Object.values(cat.sources||{}).some(source=>source.status==='error');
  const fresh=['ok','partial'].includes(cat.status)&&elec.status==='ok'&&!failed&&!refreshing;
  setSourceHealth(refreshing?'Actualisation en cours…':fresh?'Sources à jour':failed?'Actualisation en échec':'Données à actualiser',refreshing?'loading':fresh?'success':failed?'error':'pending');
}

function renderCatalogStatuses() {
  const host = $('catalog-status-list'); host.replaceChildren();
  const sourceStates = data.catalog_sync?.sources || {};
  const sources = data.catalog_sources || [];
  const failedSources = sources.filter(source => sourceStates[source.id]?.status === 'error');
  const catalogFailed = failedSources.length || (data.catalog_sync?.last_error ? 1 : 0);
  const indicator = $('catalog-error-indicator');
  if (indicator) {
    const english = data.app_settings.language === 'en';
    indicator.classList.toggle('hidden', !catalogFailed);
    if (catalogFailed) {
      indicator.textContent = english ? `${catalogFailed} ${catalogFailed === 1 ? 'failure' : 'failures'}` : `${catalogFailed} ${catalogFailed === 1 ? 'échec' : 'échecs'}`;
      const failedNames = failedSources.map(source => source.name).join(', ');
      indicator.title = failedNames || (english ? 'Catalogue refresh failed; open the panel for details.' : 'Actualisation de catalogue échouée; ouvrez le panneau pour le détail.');
      indicator.setAttribute('aria-label', english ? `${catalogFailed} catalogue refresh failure${catalogFailed === 1 ? '' : 's'}. Open the panel for details.` : `${catalogFailed} échec${catalogFailed === 1 ? '' : 's'} d’actualisation de catalogue. Ouvrez le panneau pour le détail.`);
    } else {
      indicator.removeAttribute('title');
      indicator.removeAttribute('aria-label');
    }
  }
  if (!sources.length) { host.textContent = data.app_settings.language==='en'?'No catalogues configured.':'Aucun catalogue configuré.'; }
  for (const source of sources) {
    const state = sourceStates[source.id] || {status: source.enabled === false ? 'disabled' : 'not_started'};
    const row = document.createElement('div'); row.className = 'catalog-status-row';
    const name = document.createElement('b'); name.textContent = source.name;
    const badge = document.createElement('span'); badge.className = `catalog-status-badge status-${state.status}`;
    const labels=data.app_settings.language==='en'?{pending:'Pending',loading:'Refreshing…',success:'Current',error:'Failed',disabled:'Disabled',duplicate:'Duplicate URL',not_started:'Not refreshed yet'}:{pending:'En attente',loading:'Actualisation…',success:'À jour',error:'Échec',disabled:'Désactivé',duplicate:'URL en double',not_started:'Pas encore actualisé'};
    badge.textContent = state.rate_limited ? (data.app_settings.language==='en'?'Retry scheduled':'Reprise planifiée') : (labels[state.status] || state.status);
    row.append(name, badge);
    const detail = document.createElement('span'); detail.className = 'catalog-status-detail';
    if (state.status === 'error') {
      const english = data.app_settings.language === 'en';
      const lastSuccess = state.last_success
        ? (window.radisFormatDate ? window.radisFormatDate(state.last_success,{dateStyle:'short',timeStyle:'short'}) : new Date(state.last_success).toLocaleString(localeCode()))
        : (english ? 'no previous success' : 'aucun succès précédent');
      const retryAt=state.rate_limited&&state.retry_at?` · ${english?'Retry after':'Reprise après'} ${window.radisFormatDate?window.radisFormatDate(state.retry_at,{dateStyle:'short',timeStyle:'short'}):new Date(state.retry_at).toLocaleString(localeCode())}`:'';
      const previousSource=state.last_success_url&&state.url&&state.last_success_url!==state.url?` · ${english?'Last valid URL':'Dernière URL valide'}: ${state.last_success_url}`:'';
      const errorText = state.rate_limited
        ? (english ? 'The supplier rate-limited this request; the worker will retry after the scheduled delay.' : 'La boutique a limité cette requête; le worker réessaiera à l’heure prévue après son délai de reprise.')
        : (state.last_error || (english ? 'Unknown error' : 'Erreur inconnue'));
      detail.textContent = `${errorText} · ${english ? 'Last success' : 'Dernier succès'} : ${lastSuccess}${retryAt}${previousSource}`;
    }
    else if (state.status === 'duplicate') detail.textContent = data.app_settings.language==='en'?`Duplicate of ${state.duplicate_of}`:`Même URL que ${state.duplicate_of}`;
    else if (state.count != null) detail.textContent = `${state.count} ${data.app_settings.language==='en'?'items':'références'}${state.last_success ? ` · ${window.radisFormatDate?window.radisFormatDate(state.last_success,{dateStyle:'short',timeStyle:'short'}):new Date(state.last_success).toLocaleString(localeCode())}` : ''}`;
    else if (state.status === 'loading' || state.status === 'pending') detail.textContent = data.app_settings.language==='en'?'Collecting product data and prices':'Collecte des références et des prix';
    row.append(detail); host.append(row);
  }
  const log = $('catalog-refresh-log'); log.replaceChildren();
  const latest = (data.refresh_log || [])[0];
  if (latest) {
    const title = document.createElement('b');
    const stamp=window.radisFormatDate?window.radisFormatDate(latest.completed_at||latest.at,{dateStyle:'short',timeStyle:'short'}):new Date(latest.completed_at||latest.at).toLocaleString(localeCode());
    title.textContent = data.app_settings.language==='en'?`Log ${latest.status==='running'?'— refresh in progress':`— ${stamp}`}`:`Journal ${latest.status === 'running' ? '— actualisation en cours' : `— ${stamp}`}`;
    const messages = document.createElement('ul');
    for (const message of (latest.messages || []).slice(-8)) { const item = document.createElement('li'); item.textContent = message; messages.append(item); }
    log.append(title, messages);
  }
}

async function loadQuotes() {
  if(!$('quote-history'))return;
  try {
    const response = await fetch(`/api/quotes${$('quote-mine')?.checked?'?mine=true':''}`); if (!response.ok) throw new Error(); quoteCache = await response.json(); renderQuotes();
  } catch { $('quote-history').textContent = data?.app_settings?.language==='en'?'History is unavailable.':'Historique indisponible.'; }
}

async function loadInvoices() {
  try {
    const response = await fetch(`/api/invoices${$('invoice-mine')?.checked?'?mine=true':''}`); if (!response.ok) throw new Error(); invoiceCache = await response.json();
    renderInvoices();
  } catch { $('invoice-history').textContent = data.app_settings.language==='en'?'Invoice history is unavailable.':'Historique des factures indisponible.'; }
}

function renderDocumentPager(hostId, page, total, pageSize, kind, english, changePage) {
  const host=$(hostId);if(!host)return;
  host.replaceChildren();
  const pageCount=Math.max(1,Math.ceil(total/pageSize));
  const current=Math.min(Math.max(1,page),pageCount);
  const start=total?(current-1)*pageSize+1:0,end=Math.min(current*pageSize,total);
  const previous=document.createElement('button');previous.type='button';previous.className='button button-light';
  previous.textContent=english?'Previous':'Précédent';previous.disabled=current<=1;previous.onclick=()=>changePage(current-1);
  const label=document.createElement('span');
  label.textContent=english?`${start}–${end} of ${total} ${kind} · page ${current} of ${pageCount}`:`${start}–${end} sur ${total} ${kind} · page ${current} sur ${pageCount}`;
  const next=document.createElement('button');next.type='button';next.className='button button-light';
  next.textContent=english?'Next':'Suivant';next.disabled=current>=pageCount;next.onclick=()=>changePage(current+1);
  host.append(previous,label,next);
}

function renderEmailDelivery(host,delivery,english){
  if(!delivery)return;
  const line=document.createElement('small');line.className=`email-delivery-state ${delivery.status}`;
  const labels=english?{queued:'Email queued',sending:'Email sending',sent:'Email sent',failed:'Email failed',uncertain:'Email status uncertain'}:{queued:'E-mail en file',sending:'E-mail en cours',sent:'E-mail envoyé',failed:'Échec e-mail',uncertain:'État e-mail incertain'};
  line.textContent=labels[delivery.status]||delivery.status;
  if(['failed','uncertain'].includes(delivery.status)){
    if(delivery.recipient)line.textContent+=` · ${delivery.recipient}`;
    if(delivery.error)line.textContent+=` · ${delivery.error}`;
  }
  host.append(line);
  if(['failed','uncertain'].includes(delivery.status)&&delivery.delivery_id){
    const retry=document.createElement('button');retry.type='button';retry.className='history-link';retry.textContent=delivery.status==='uncertain'?(english?'Retry after checking SMTP':'Relancer après vérification SMTP'):(english?'Retry email':'Relancer l’e-mail');
    retry.onclick=async()=>{if(delivery.status==='uncertain'&&!window.confirm(english?'Confirm that you checked the SMTP sent folder and this message was not delivered?':'Confirmez-vous avoir vérifié la boîte d’envoi SMTP et constaté que le message n’a pas été envoyé ?'))return;retry.disabled=true;try{const response=await fetch(`/api/email-deliveries/${encodeURIComponent(delivery.delivery_id)}/retry`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm_uncertain:delivery.status==='uncertain'})}),result=await response.json();if(!response.ok)throw new Error(result.detail||'Relance impossible.');line.textContent=english?'Email queued for retry.':'Nouvel essai e-mail placé en file.';const sent=await waitForEmailDelivery(delivery.delivery_id);line.textContent=sent.message;window.radisRefreshEmailDeliveryBadges?.();}catch(error){line.textContent=error.message;retry.disabled=false;}finally{if(!retry.disabled)host.append(retry);}};
    host.append(retry);
  }
}

function renderQuotes() {
  if(!$('quote-history'))return;
  const query = ($('quote-search')?.value || '').trim().toLocaleLowerCase('fr');
  const quotes = quoteCache.filter(quote => `${quote.number || ''} ${quote.client?.name || ''}`.toLocaleLowerCase('fr').includes(query));
  const host = $('quote-history'); host.replaceChildren();
  const english=data.app_settings.language==='en';
  if (!quotes.length) { const own=$('quote-mine')?.checked;host.textContent = english?(quoteCache.length?'No matching quote.':own?'No quote created by your account.':'No saved quotes.'):(quoteCache.length ? 'Aucun devis correspondant.' : own?'Aucun devis créé par votre compte.':'Aucun devis enregistré.');renderDocumentPager('quote-pager',1,0,DOCUMENT_PAGE_SIZE,english?'quotes':'devis',english,()=>{});return; }
  const pageCount=Math.max(1,Math.ceil(quotes.length/DOCUMENT_PAGE_SIZE));quotePage=Math.min(Math.max(1,quotePage),pageCount);
  for (const quote of quotes.slice((quotePage-1)*DOCUMENT_PAGE_SIZE,quotePage*DOCUMENT_PAGE_SIZE)) {
    const row = document.createElement('div'); row.className = 'history-row';
    const title = document.createElement('b'); title.textContent = `${quote.number} · ${quote.client?.name || (data.app_settings.language==='en'?'Customer':'Client')} · v${quote.version || 1}`;
    const english=data.app_settings.language==='en';
    const author=quote.created_by|| (english?'author not recorded':'auteur non renseigné');
    const meta = document.createElement('span'); meta.textContent = `${quote.date} · ${english?'by':'par'} ${author}${quote.updated_by&&quote.updated_by!==quote.created_by?` · ${english?'updated by':'modifié par'} ${quote.updated_by}`:''} · ${money(quote.calculation?.sale_ttc_total, quote.currency || 'EUR')}`;
    const delivery= document.createElement('span');delivery.className='email-delivery-row';renderEmailDelivery(delivery,quote.email_delivery,english);
    const link = document.createElement('a'); link.href = `/api/quotes/${encodeURIComponent(quote.id)}.pdf`; link.textContent = 'PDF'; link.className = 'history-link'; link.target='_blank'; link.rel='noopener';
    const send = document.createElement('button'); send.type = 'button'; send.className = 'history-link history-send'; send.textContent = english?'Send':'Envoyer';
    send.addEventListener('click', async () => {
      const recipient = window.prompt(english?'Recipient email address:':'Adresse e-mail du destinataire :', quote.client?.email || '');
      if (recipient === null) return;
      send.disabled = true;
      try { const result = await sendQuote(quote.id, recipient); $('quote-status').textContent = result.message; }
      catch (error) { $('quote-status').textContent = error.message;if(error.deliveryId)addEmailRetry($('quote-status'),error.deliveryId,english,error.uncertain); }
      finally { send.disabled = false; }
    });
    const edit = document.createElement('button'); edit.type='button'; edit.className='history-link history-edit'; edit.textContent=english?'Load / edit':'Charger / modifier';
    edit.addEventListener('click', () => { if(document.body.dataset.page==='calculator')editQuote(quote);else location.href=`/?edit=${encodeURIComponent(quote.id)}`; });
    const remove=document.createElement('button'); remove.type='button'; remove.className='history-link history-delete'; remove.textContent=english?'Delete':'Supprimer';
    remove.onclick=async()=>{if(!window.confirm(english?`Delete quote ${quote.number}? This removes its PDFs and saved versions.`:`Supprimer le devis ${quote.number} ? Ses PDF et ses versions enregistrées seront supprimés.`))return;try{const response=await fetch(`/api/quotes/${encodeURIComponent(quote.id)}`,{method:'DELETE'});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Suppression impossible.');$('quote-status').textContent=english?`Quote ${result.number} deleted.`:`Devis ${result.number} supprimé.`;await loadQuotes();}catch(error){$('quote-status').textContent=error.message;}};
    row.append(title, meta, delivery, link, edit, send, remove); host.append(row);
  }
  renderDocumentPager('quote-pager',quotePage,quotes.length,DOCUMENT_PAGE_SIZE,english?'quotes':'devis',english,page=>{quotePage=page;renderQuotes();});
}

function localDatePlusDays(days) {
  const value=window.radisNow?window.radisNow():new Date(),zone=window.radisTimeZone||'Europe/Brussels';
  const parts=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(value);
  const dateParts=Object.fromEntries(parts.filter(part=>part.type!=='literal').map(part=>[part.type,Number(part.value)]));
  const result=new Date(Date.UTC(dateParts.year,dateParts.month-1,dateParts.day+Math.max(0,Number(days)||0)));
  return `${result.getUTCFullYear()}-${String(result.getUTCMonth()+1).padStart(2,'0')}-${String(result.getUTCDate()).padStart(2,'0')}`;
}

function updateInvoiceTaxTreatmentFields(){
  const treatment=$('invoice-tax-treatment').value;
  const needsVatNumber=['reverse_charge','intra_eu_goods'].includes(treatment);
  $('invoice-customer-vat').required=needsVatNumber;
  $('invoice-custom-mention-field').classList.toggle('hidden',treatment!=='other');
  $('invoice-vat-mention-custom').required=treatment==='other';
}

function configureInvoiceTaxTreatment(quote){
  const section=$('invoice-tax-treatment-section'),franchiseMention=$('invoice-franchise-mention');
  const field=$('invoice-tax-treatment-field'),help=$('invoice-tax-treatment-help'),select=$('invoice-tax-treatment');
  const rate=Number(quote?.vat_rate??0),settings=data?.app_settings||{},regime=settings.vat_regime||'standard',en=settings.language==='en';
  section.classList.add('hidden');franchiseMention.classList.add('hidden');field.classList.add('hidden');help.classList.add('hidden');
  $('invoice-custom-mention-field').classList.add('hidden');$('invoice-vat-mention-custom').required=false;
  $('invoice-customer-vat').required=false;select.required=false;
  if(!Number.isFinite(rate)||rate>0)return;
  section.classList.remove('hidden');
  if(regime==='be_small_business'||regime==='fr_franchise_base'){
    franchiseMention.classList.remove('hidden');
    franchiseMention.textContent=regime==='be_small_business'
      ?(en?'The PDF will add the Belgian small-business exemption wording. Confirm that the scheme covers this transaction and customer.':'Le PDF ajoutera la mention de franchise belge. Vérifiez que cette franchise couvre bien cette opération et ce client.')
      :(en?'The PDF will add the French exemption wording valid on the invoice date. Confirm that the scheme covers this transaction and customer.':'Le PDF ajoutera la mention de franchise française applicable à la date de facture. Vérifiez que cette franchise couvre bien cette opération et ce client.');
    return;
  }
  const country=settings.company_country||'BE';
  const options=[[en?'Choose the legal reason…':'Choisir le motif légal…',''],[en?'Reverse charge — B2B customer accounts for VAT':'Autoliquidation — client professionnel redevable','reverse_charge']];
  if(country==='BE')options.push([en?'Intra-EU supply of goods — buyer VAT ID and transport evidence required':'Livraison intracommunautaire de biens — n° TVA du client et preuve de transport requis','intra_eu_goods'],[en?'Export of goods outside the EU — customs export evidence required':'Exportation de biens hors UE — preuve douanière d’exportation requise','export_goods'],[en?'B2B service supplied to a customer outside Belgium':'Prestation B2B fournie à un client hors de Belgique','non_eu_b2b_services']);
  if(country==='FR')options.push([en?'Intra-EU supply of goods — buyer VAT ID and transport evidence required':'Livraison intracommunautaire de biens — n° TVA du client et preuve de transport requis','intra_eu_goods'],[en?'Export of goods outside the EU — customs export evidence required':'Exportation de biens hors UE — preuve douanière d’exportation requise','export_goods'],[en?'B2B service supplied to a customer outside France':'Prestation B2B fournie à un client hors de France','non_eu_b2b_services']);
  options.push([en?'Other exemption — enter the applicable legal wording':'Autre motif d’exonération — saisir la mention applicable','other']);
  select.replaceChildren(...options.map(([label,value])=>new Option(label,value)));
  field.classList.remove('hidden');help.classList.remove('hidden');select.required=true;
  help.textContent=en?'For reverse charge and intra-EU goods, enter the customer and issuer VAT IDs. Keep evidence for the selected treatment. RADIS does not verify VIES, customer location or eligibility.':'Pour l’autoliquidation et la livraison intracommunautaire, renseignez les n° TVA du client et de l’émetteur. Conservez les justificatifs du traitement choisi. RADIS ne vérifie ni VIES, ni le lieu du client, ni l’éligibilité.';
  updateInvoiceTaxTreatmentFields();
}

function openInvoiceDialog(quote) {
  quoteToInvoice=quote; $('invoice-customer-name').value=quote.client?.name||''; $('invoice-customer-email').value=quote.client?.email||'';
  $('invoice-customer-vat').value=''; $('invoice-customer-address').value='';
  $('invoice-tax-treatment').value='';$('invoice-vat-mention-custom').value='';configureInvoiceTaxTreatment(quote);
  $('invoice-dialog-status').textContent='';
  $('invoice-due-date').value=localDatePlusDays(data.app_settings.payment_terms_days??30);
  $('invoice-dialog').showModal();
}

function invoiceStatus(invoice) {
  if(invoice.status==='unpaid' && invoice.due_date < localDatePlusDays(0)) return 'overdue';
  return invoice.status||'unpaid';
}

function renderInvoices() {
  const host=$('invoice-history'); host.replaceChildren();
  const english=data.app_settings.language==='en';
  const query=($('invoice-search')?.value||'').trim().toLocaleLowerCase(english?'en':'fr');
  const filter=$('invoice-filter')?.value||'all';
  const labels=english?{unpaid:'Unpaid',overdue:'Overdue',paid:'Paid',cancelled:'Cancelled'}:{unpaid:'À payer',overdue:'En retard',paid:'Payée',cancelled:'Annulée'};
  const records=invoiceCache.filter(invoice=>{
    const searchable=[invoice.invoice_number,invoice.source_quote_number,invoice.bill_to?.name,invoice.bill_to?.email,invoice.bill_to?.vat_number].join(' ').toLocaleLowerCase(english?'en':'fr');
    const status=invoiceStatus(invoice);
    return searchable.includes(query)&&(filter==='all'||filter===status||(filter==='unpaid'&&status==='overdue'));
  });
  if(!records.length){const own=$('invoice-mine')?.checked;host.textContent=english?(invoiceCache.length?'No matching invoices.':own?'No invoices created by your account.':'No invoices saved yet.'):(invoiceCache.length?'Aucune facture correspondante.':own?'Aucune facture créée par votre compte.':'Aucune facture enregistrée.');renderDocumentPager('invoice-pager',1,0,DOCUMENT_PAGE_SIZE,english?'invoices':'factures',english,()=>{});return;}
  const pageCount=Math.max(1,Math.ceil(records.length/DOCUMENT_PAGE_SIZE));invoicePage=Math.min(Math.max(1,invoicePage),pageCount);
  for(const invoice of records.slice((invoicePage-1)*DOCUMENT_PAGE_SIZE,invoicePage*DOCUMENT_PAGE_SIZE)){
    const status=invoiceStatus(invoice); const row=document.createElement('article'); row.className='invoice-row';
    const heading=document.createElement('div'); heading.className='invoice-heading';
    const number=document.createElement('b'); number.textContent=`${invoice.invoice_number} · ${invoice.bill_to?.name|| (english?'Customer':'Client')}`;
    const sub=document.createElement('small'); sub.textContent=`${english?'Quote':'Devis'} ${invoice.source_quote_number||'—'} · ${english?'issued':'émise'} ${invoice.invoice_date?(window.radisFormatDate?window.radisFormatDate(invoice.invoice_date,{dateStyle:'short'}):invoice.invoice_date):'—'} · ${english?'by':'par'} ${invoice.created_by||(english?'author not recorded':'auteur non renseigné')}`; heading.append(number,sub);
    if(invoice.events?.length){const history=document.createElement('details');history.className='invoice-events';const summary=document.createElement('summary');summary.textContent=english?'Activity history':'Historique des actions';const list=document.createElement('ul');for(const event of [...invoice.events].reverse()){const item=document.createElement('li');const stamp=event.at?(window.radisFormatDate?window.radisFormatDate(event.at,{dateStyle:'short',timeStyle:'short'}):new Date(event.at).toLocaleString(localeCode())):'';item.textContent=`${stamp}${stamp?' · ':''}${event.details||event.type}`;list.append(item);}history.append(summary,list);heading.append(history);}
    const meta=document.createElement('div'); meta.className='invoice-meta';
    const amount=document.createElement('b'); amount.textContent=money(invoice.calculation?.sale_ttc_total,invoice.currency||'EUR');
    const due=document.createElement('span'); due.textContent=`${english?'Due':'Échéance'} · ${invoice.due_date?(window.radisFormatDate?window.radisFormatDate(invoice.due_date,{dateStyle:'short'}):invoice.due_date):'—'}`; meta.append(amount,due);
    const badge=document.createElement('span'); badge.className=`invoice-status ${status}`; badge.textContent=labels[status]||status;
    const actions=document.createElement('div'); actions.className='invoice-actions';
    const pdf=document.createElement('a'); pdf.href=`/api/invoices/${encodeURIComponent(invoice.id)}.pdf`; pdf.className='history-link'; pdf.textContent='PDF'; pdf.target='_blank'; pdf.rel='noopener'; actions.append(pdf);
    const send=document.createElement('button'); send.type='button'; send.className='history-link'; send.textContent=english?'Email':'E-mail'; send.disabled=status==='cancelled';
    send.onclick=async()=>{const recipient=window.prompt(english?'Invoice recipient email:':'Adresse e-mail pour la facture :',invoice.bill_to?.email||'');if(recipient===null)return;send.disabled=true;try{const response=await fetch(`/api/invoices/${encodeURIComponent(invoice.id)}/email`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({recipient})});const queued=await response.json();if(!response.ok)throw new Error(queued.detail||'Envoi impossible.');$('invoice-status-message').textContent=english?'Invoice email queued…':'E-mail de facture placé dans la file…';const result=await waitForEmailDelivery(queued.delivery_id);$('invoice-status-message').textContent=result.message|| (english?'Invoice email sent.':'E-mail de facture envoyé.');await loadInvoices();}catch(error){$('invoice-status-message').textContent=error.message;if(error.deliveryId)addEmailRetry($('invoice-status-message'),error.deliveryId,english,error.uncertain);}finally{send.disabled=false;}}; actions.append(send);
    if(invoice.status==='unpaid'){
      const dueInput=document.createElement('input');dueInput.type='date';dueInput.className='invoice-due-input';dueInput.value=invoice.due_date||'';dueInput.setAttribute('aria-label',english?'Change due date':'Modifier la date d’échéance');
      dueInput.onchange=async()=>{try{await updateInvoice(invoice.id,{due_date:dueInput.value});}catch(error){$('invoice-status-message').textContent=error.message;await loadInvoices();}};actions.append(dueInput);
      const paid=document.createElement('button');paid.type='button';paid.className='button button-primary';paid.textContent=english?'Mark paid':'Marquer payée';paid.onclick=async()=>{if(!window.confirm(english?'Mark this invoice as paid? This cannot be undone.':'Marquer cette facture comme payée ? Cette action est définitive.'))return;try{await updateInvoice(invoice.id,{status:'paid'});}catch(error){$('invoice-status-message').textContent=error.message;}};actions.append(paid);
      const cancel=document.createElement('button');cancel.type='button';cancel.className='history-link';cancel.textContent=english?'Cancel invoice':'Annuler facture';cancel.onclick=async()=>{if(!window.confirm(english?'Cancel this invoice? It will remain in the archive.':'Annuler cette facture ? Elle restera dans les archives.'))return;try{await updateInvoice(invoice.id,{status:'cancelled'});}catch(error){$('invoice-status-message').textContent=error.message;}};actions.append(cancel);
    }
    if(invoice.status==='unpaid'||invoice.status==='cancelled'||window.radisAuth?.user?.roles?.includes('admin')){
      const remove=document.createElement('button');remove.type='button';remove.className='history-link history-delete';remove.textContent=english?'Delete':'Supprimer';
      remove.onclick=async()=>{if(!window.confirm(english?`Permanently delete invoice ${invoice.invoice_number} and its PDF?`:`Supprimer définitivement la facture ${invoice.invoice_number} et son PDF ?`))return;try{const response=await fetch(`/api/invoices/${encodeURIComponent(invoice.id)}`,{method:'DELETE'});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Suppression impossible.');$('invoice-status-message').textContent=english?`Invoice ${result.invoice_number} deleted.`:`Facture ${result.invoice_number} supprimée.`;await loadInvoices();await loadAvailableQuotes();}catch(error){$('invoice-status-message').textContent=error.message;}};actions.append(remove);
    }
      const details=document.createElement('div');details.className='invoice-row-details';details.append(badge);if(invoice.vat_mention){const taxNote=document.createElement('span');taxNote.className='invoice-tax-note';taxNote.textContent=`${english?'VAT note':'Mention TVA'} · ${invoice.vat_mention}`;details.append(taxNote);}renderEmailDelivery(details,invoice.email_delivery,english);row.append(heading,meta,details,actions);host.append(row);
  }
  renderDocumentPager('invoice-pager',invoicePage,records.length,DOCUMENT_PAGE_SIZE,english?'invoices':'factures',english,page=>{invoicePage=page;renderInvoices();});
}

async function updateInvoice(id,payload) {
  const response=await fetch(`/api/invoices/${encodeURIComponent(id)}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const result=await response.json();if(!response.ok)throw new Error(result.detail||'Impossible de mettre à jour la facture.');
  $('invoice-status-message').textContent=data.app_settings.language==='en'?'Invoice updated.':'Facture mise à jour.';await loadInvoices();await loadAvailableQuotes();return result;
}

function showIssuedInvoiceStatus(invoice,english,extra=''){
  const host=$('invoice-status-message');
  const number=invoice.invoice_number||'';
  host.replaceChildren(document.createTextNode(english?`Invoice ${number} issued. `:`Facture ${number} émise. `));
  const pdf=document.createElement('a');pdf.href=invoice.pdf_url||`/api/invoices/${encodeURIComponent(invoice.id)}.pdf`;
  pdf.className='history-link';pdf.textContent=english?'Open PDF':'Ouvrir le PDF';pdf.target='_blank';pdf.rel='noopener';host.append(pdf);
  if(extra)host.append(document.createTextNode(` · ${extra}`));
  return host;
}

async function queueInvoiceEmail(invoiceId,recipient){
  const response=await fetch(`/api/invoices/${encodeURIComponent(invoiceId)}/email`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({recipient})});
  const queued=await response.json();if(!response.ok)throw new Error(queued.detail||'Impossible de placer l’e-mail en file.');
  return queued;
}

function addInvoiceEmailRetry(host,invoice,recipient,english,deliveryId='',confirmUncertain=false){
  const retry=document.createElement('button');retry.type='button';retry.className='button button-light';
  retry.textContent=confirmUncertain?(english?'Retry after checking SMTP':'Relancer après vérification SMTP'):(english?'Retry email':'Relancer l’e-mail');
  retry.onclick=async()=>{
    retry.disabled=true;
    try{
      let activeDeliveryId=deliveryId;
      if(activeDeliveryId){
        if(confirmUncertain&&!window.confirm(english?'Confirm that you checked the SMTP sent folder and this message was not delivered?':'Confirmez-vous avoir vérifié la boîte d’envoi SMTP et constaté que le message n’a pas été envoyé ?')){retry.disabled=false;return;}
        const response=await fetch(`/api/email-deliveries/${encodeURIComponent(activeDeliveryId)}/retry`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm_uncertain:confirmUncertain})});
        const result=await response.json();if(!response.ok)throw new Error(result.detail||'Relance impossible.');
      }else{
        const queued=await queueInvoiceEmail(invoice.id,recipient);activeDeliveryId=queued.delivery_id;
      }
      showIssuedInvoiceStatus(invoice,english,english?'Email retry queued…':'Nouvel essai e-mail placé en file…');
      try{
        const sent=await waitForEmailDelivery(activeDeliveryId);
        showIssuedInvoiceStatus(invoice,english,sent.message);
        await loadInvoices();
      }catch(error){
        const delivery=error.deliveryId||activeDeliveryId;
        showIssuedInvoiceStatus(invoice,english,error.message);
        addInvoiceEmailRetry(host,invoice,recipient,english,delivery,Boolean(error.uncertain));
      }
    }catch(error){
      showIssuedInvoiceStatus(invoice,english,error.message);
      retry.disabled=false;host.append(document.createTextNode(' '),retry);
    }
  };
  host.append(document.createTextNode(' '),retry);
}

async function sendInvoiceEmailAfterIssue(invoice,recipient,english){
  const host=$('invoice-status-message');
  try{
    const queued=await queueInvoiceEmail(invoice.id,recipient);
    showIssuedInvoiceStatus(invoice,english,english?'Email queued…':'E-mail placé dans la file…');
    try{
      const sent=await waitForEmailDelivery(queued.delivery_id);
      showIssuedInvoiceStatus(invoice,english,sent.message);
      await loadInvoices();
    }catch(error){
      const delivery=error.deliveryId||queued.delivery_id;
      showIssuedInvoiceStatus(invoice,english,error.message);
      addInvoiceEmailRetry(host,invoice,recipient,english,delivery,Boolean(error.uncertain));
    }
  }catch(error){
    showIssuedInvoiceStatus(invoice,english,english?`Email could not be queued: ${error.message}`:`E-mail non placé en file : ${error.message}`);
    addInvoiceEmailRetry(host,invoice,recipient,english);
  }
}

async function submitInvoice(event) {
  event.preventDefault();if(!quoteToInvoice)return;
  const button=$('invoice-create');button.disabled=true;
  const bill_to={name:$('invoice-customer-name').value.trim(),email:$('invoice-customer-email').value.trim(),vat_number:$('invoice-customer-vat').value.trim(),address:$('invoice-customer-address').value.trim()};
  try{
    const sendByEmail=$('invoice-email-after').checked;const english=data.app_settings.language==='en';
    if(sendByEmail&&!bill_to.email)throw new Error(english?'Enter the billing email to send the invoice.':'Saisissez l’adresse e-mail du client pour lui envoyer la facture.');
    const response=await fetch(`/api/quotes/${encodeURIComponent(quoteToInvoice.id)}/invoice`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({bill_to,due_date:$('invoice-due-date').value,vat_treatment:$('invoice-tax-treatment').value,vat_mention_custom:$('invoice-vat-mention-custom').value.trim()})});
    const result=await response.json();if(!response.ok)throw new Error(result.detail||'Impossible de créer la facture.');
    $('invoice-dialog').close();$('invoice-email-after').checked=false;quoteToInvoice=null;
    showIssuedInvoiceStatus(result,english);
    await loadInvoices();await loadAvailableQuotes();
    // Refreshing the selectors can report a separate network error; keep the
    // successful invoice number and PDF visible before starting email delivery.
    showIssuedInvoiceStatus(result,english);
    if(sendByEmail)await sendInvoiceEmailAfterIssue(result,bill_to.email,english);
  }catch(error){$('invoice-dialog-status').textContent=localizedAppError(error.message);}
  finally{button.disabled=false;}
}

function restoreInputs(inputs, client = {}, quote = {}) {
  if (!inputs) return;
  const oldRate = Number(quote.exchange_rate || (quote.currency === 'EUR' || !quote.currency ? 1 : fxRate()));
  const conversion = fxRate() / (oldRate || 1);
  const fields = {quantity:'quantity', hours:'hours', minutes:'minutes', labor_minutes:'labor-minutes', failure_rate:'failure', markup_rate:'markup'};
  for (const [key, id] of Object.entries(fields)) if (inputs[key] !== undefined) $(id).value = ['failure_rate','markup_rate'].includes(key) ? Number(inputs[key]) * 100 : inputs[key];
  setVatFromSavedQuote(inputs);
  if (inputs.machine_name && data.machines[inputs.machine_name]) $('machine').value = inputs.machine_name;
  setMachineValues();
  if (editingQuoteId) {
    const savedMachine = inputs.machine || {};
    $('machine-power').textContent = savedMachine.power_w ?? '—';
    $('machine-purchase').textContent = savedMachine.purchase_eur == null ? '—' : money(savedMachine.purchase_eur, currencyCode());
    $('machine-life').textContent = savedMachine.life_hours ?? '—';
    $('machine-maintenance').textContent = savedMachine.maintenance_eur_h == null ? '—' : money(savedMachine.maintenance_eur_h, currencyCode());
    if (inputs.labor_eur_h !== undefined) $('labor-rate').value = inputs.labor_eur_h;
    if (inputs.electricity_rate !== undefined) $('manual-rate').value = inputs.electricity_rate;
  }
  const savedTariff = (data.manual_tariffs || []).find(item => item.id === inputs.tariff_id);
  $('region').value = savedTariff ? `tariff:${savedTariff.id}` : (['Wallonie','Belgique','Flandre','Bruxelles','Personnel'].includes(inputs.region) ? inputs.region : 'Personnel');
  if ($('region').value === 'Personnel') $('manual-rate').value = editingQuoteId && inputs.electricity_rate !== undefined ? inputs.electricity_rate : (personalElectricityRate() ?? '');
  const materials = inputs.materials || [];
  const materialRows = Array.from({length:Math.max(1,materials.length)}, (_,i) => {
    const material=materials[i]||{};
    const product = (data.catalog || []).find(item => item.key === material.product_key) || (data.catalog || []).find(item => material.sku && item.sku === material.sku && (!material.brand || brandFor(item) === material.brand));
    const archivedTiger=material.stock_external_source==='tigersystem'||(material.format==='TigerSystem'&&material.catalog_source==='stock');
    return {brand:product?brandFor(product):(material.brand||''),product:product?productLabel(product):(material.product||''),catalog_source:material.catalog_source||(material.stock_filament_id?'stock':'catalog'),model:material.model_g??'',support:material.support_g??'',override:material.price_eur_kg==null?'':Number(material.price_eur_kg)*conversion,stock_id:material.stock_filament_id||'',archived_tiger:archivedTiger,archived_tiger_label:material.stock_label||''};
  });
  fillMaterials(materialRows);
  const savedFees=(inputs.other_fees||[]).map(fee=>({name:fee.name||'',description:fee.description||'',price:Number(fee.price_eur??0)*conversion,quantity:fee.quantity??1}));
  if(!savedFees.length&&Number(inputs.other_eur)>0)savedFees.push({name:'Autres frais',price:inputs.other_eur,quantity:1});
  renderFees(savedFees);
  $('client-name').value = client.name || ''; $('client-email').value = client.email || ''; $('quote-validity').value = client.validity || (data.app_settings.language==='en'&&data.app_settings.default_validity==='30 jours'?'30 days':data.app_settings.default_validity);
}

function applyBranding(app) {
  const site=app.site_title||'RADIS Laboratory';
  document.title=site; $('browser-title').textContent=site;
  $('site-brand-title').textContent=site;
  $('site-heading').textContent=app.page_title==='Calculateur impression 3D'&&app.language==='en'?'3D Printing Cost Calculator':(app.page_title||'Calculateur impression 3D');
  const favicon=app.favicon_url||'/static/favicon.svg'; $('site-favicon').href=`${favicon}?v=${Date.now()}`;
  $('site-logo').src=`${app.logo_url||'/static/logo.svg'}?v=${Date.now()}`; $('site-logo').classList.remove('hidden'); $('brand-mark').classList.add('hidden');
}

function editQuote(quote) {
  editingQuoteId=quote.id;
  editingQuoteSnapshot=quote;
  quotePricingChanged=false;
  restoreInputs(quote.inputs,quote.client,quote);
  refreshPricingCurrencyLabels();
  $('project-description').value=quote.description||'';
  const en=data.app_settings.language==='en';
  $('quote-title-text').textContent=en?`Edit quote ${quote.number} · v${quote.version||1}`:`Modifier le devis ${quote.number} · v${quote.version||1}`;
  $('quote-button').textContent=en?'Save changes':'Enregistrer les modifications'; $('quote-send-button').classList.add('hidden'); $('new-quote-button').classList.remove('hidden');
  $('quote-status').textContent=en?`Editing ${quote.number} · version ${quote.version||1}`:`Modification de ${quote.number} · version ${quote.version||1}`;
  if (document.querySelector('.quote-card')) window.scrollTo({top:document.querySelector('.quote-card').offsetTop-20,behavior:'smooth'});
  scheduleCalculation();
}
function resetNewQuote() {
  editingQuoteId=null;
  editingQuoteSnapshot=null;
  quotePricingChanged=false;
  for (const id of ['client-name','client-email','project-description','hours','minutes','labor-minutes','failure','markup','manual-rate']) $(id).value='';
  $('quantity').value='1'; $('region').value=''; $('manual-rate').value=''; fillRegions(); $('quote-validity').value=data.app_settings.language==='en'&&data.app_settings.default_validity==='30 jours'?'30 days':(data.app_settings.default_validity||'30 jours');
  applyQuoteDefaults();
  refreshPricingCurrencyLabels();
  if (!data.machines[$('machine').value]) $('machine').value=Object.keys(data.machines)[0]||'';
  setMachineValues(); fillMaterials([{}]); renderFees([{name:'',price:'',quantity:'1'}]);
  const en=data.app_settings.language==='en'; $('quote-title-text').textContent=en?'Create PDF quote':'Créer un devis PDF'; $('quote-button').textContent=en?'Generate PDF quote':'Générer le devis PDF'; $('quote-send-button').textContent=en?'Create and email quote':'Créer et envoyer par e-mail'; $('new-quote-button').textContent=en?'New quote':'Nouveau devis'; $('quote-send-button').classList.remove('hidden'); $('new-quote-button').classList.add('hidden'); $('quote-status').textContent='';$('quote-status').classList.remove('quote-status-error');
  calculateNow();
}

async function loadBootstrap() {
  const response = await fetch('/api/bootstrap'); data = await response.json();
  if (!response.ok) throw new Error(data.detail || 'Connexion expirée.');
  applyLocale(data.app_settings?.language || 'fr');
  refreshFeeTemplateOptions();
  applyBranding(data.app_settings||{});
}

async function initCalculator() {
  try {
    await loadBootstrap();
    let stockOptionsError='';
    try{const response=await fetch('/api/stock/filament-options');if(response.ok)stockOptions=await response.json();else{const failure=await response.json().catch(()=>({}));stockOptionsError=failure.detail||'Impossible de charger les bobines du stock.';}}catch(error){stockOptionsError=error.message||'Impossible de charger les bobines du stock.';stockOptions=[];}
    const stockNote=$('stock-quote-note');if(stockNote&&data.app_settings.stock_source==='tigersystem'){
      const taxEnabled=data.app_settings.tigersystem_material_vat_enabled===true,rate=Number(data.app_settings.tigersystem_material_vat_rate??21);
      const taxNotice=data.app_settings.language==='en'
        ?(taxEnabled?`The configured ${rate}% VAT is added to material cost.`:'VAT is not added; enable it in Settings if needed.')
        :(taxEnabled?`La TVA configurée de ${rate}% est ajoutée au coût matière.`:'La TVA n’est pas ajoutée; activez-la dans les paramètres si nécessaire.');
      stockNote.textContent=data.app_settings.language==='en'?`TigerSystem stock is read-only. Product prices are excl. VAT. ${taxNotice} A manual override is treated as final. Quotes do not deduct external stock.`:`Le stock TigerSystem est en lecture seule. Ses prix produit sont HT. ${taxNotice} Un prix forcé est considéré comme final. Les devis ne déduisent pas le stock externe.`;
    }
    fillMachines(); fillRegions(); fillMaterials([{}]); renderFees([{name:'',price:'',quantity:'1'}]); applyQuoteDefaults(); paintFreshness(); renderCatalogStatuses();
    if(stockOptionsError)setQuoteStatus(stockOptionsError,true);
    $('quote-validity').value=data.app_settings.language==='en'&&data.app_settings.default_validity==='30 jours'?'30 days':(data.app_settings.default_validity||'30 jours');
    $('region').addEventListener('change',()=>{if($('region').value==='Personnel')$('manual-rate').value=personalElectricityRate()??'';});
    const pricingControls = new Set(['machine','quantity','hours','minutes','region','labor-minutes','failure','markup','vat']);
    document.querySelectorAll('input,select').forEach(node => { if (!node.closest('#materials-body') && !node.closest('#fees-body')) {
      const onChange = event => { if (pricingControls.has(event.currentTarget.id)) markQuotePricingChanged(); scheduleCalculation(); };
      node.addEventListener('input', onChange); node.addEventListener('change', onChange);
    } });
    $('refresh-button').addEventListener('click', refresh);
    $('quote-button').addEventListener('click', createQuote);
    $('quote-send-button').addEventListener('click', () => createQuote(true)); $('new-quote-button').addEventListener('click',resetNewQuote);
    $('add-material').addEventListener('click',()=>{markQuotePricingChanged();const rows=currentMaterials();rows.push({});fillMaterials(rows,true);scheduleCalculation();});
    $('add-fee').addEventListener('click',()=>{markQuotePricingChanged();const fees=currentFees();fees.push({name:'',price:'',quantity:'1'});renderFees(fees);});
    $('fee-template-select').addEventListener('change',()=>{$('add-fee-template').disabled=!$('fee-template-select').value;});
    $('add-fee-template').addEventListener('click',()=>{const selected=Number($('fee-template-select').value),template=data.app_settings.custom_fee_templates?.[selected];if(!template)return;markQuotePricingChanged();const fees=currentFees();fees.push({name:template.name,description:template.description||'',price:Number(template.price_eur||0)*fxRate(),quantity:'1'});renderFees(fees);$('fee-template-select').value='';$('add-fee-template').disabled=true;scheduleCalculation();});
    $('machine').addEventListener('change', () => { setMachineValues(); scheduleCalculation(); });
    await calculateNow();
    const editId=new URLSearchParams(location.search).get('edit');
    if(editId){const response=await fetch('/api/quotes');const quotes=await response.json();const quote=quotes.find(item=>item.id===editId);if(quote)editQuote(quote);else setQuoteStatus('Devis introuvable',true);}
    pollBootstrap();
  } catch { setSourceHealth(data?.app_settings?.language==='en'?'Server unavailable':'Serveur indisponible','error'); }
}

async function loadAvailableQuotes() {
  const select=$('invoice-source-quote'); if(!select)return;
  const english=data.app_settings.language==='en';
  try{
    const response=await fetch('/api/quotes/available-for-invoice');const rows=await response.json();if(!response.ok)throw new Error(rows.detail||'Quotes unavailable.');
    select.replaceChildren();const placeholder=document.createElement('option');placeholder.value='';placeholder.textContent=english?'Select a quote…':'Sélectionner un devis…';select.append(placeholder);
    for(const quote of rows){const option=document.createElement('option');option.value=quote.id;option.textContent=`${quote.number} · ${quote.client?.name|| (english?'Customer':'Client')} · ${money(quote.calculation?.sale_ttc_total,quote.currency||'EUR')}`;option._quote=quote;select.append(option);}
    $('open-invoice-dialog').disabled=!rows.length;
  }catch(error){$('invoice-status-message').textContent=localizedAppError(error.message);$('open-invoice-dialog').disabled=true;}
}

async function initQuotes() {
  try{await window.radisAuthReady;await loadBootstrap();$('quote-search').addEventListener('input',()=>{quotePage=1;renderQuotes();});$('quote-mine').addEventListener('change',()=>{quotePage=1;loadQuotes();});await loadQuotes();}
  catch{$('quote-history').textContent=data?.app_settings?.language==='en'?'Quote history is unavailable.':'Historique des devis indisponible.';}
}

async function initInvoices() {
  try{
    await window.radisAuthReady;
    await loadBootstrap();
    $('invoice-search').addEventListener('input',()=>{invoicePage=1;renderInvoices();});$('invoice-filter').addEventListener('change',()=>{invoicePage=1;renderInvoices();});$('invoice-mine').addEventListener('change',()=>{invoicePage=1;loadInvoices();});
    $('invoice-form').addEventListener('submit',submitInvoice);$('invoice-cancel').addEventListener('click',()=>{$('invoice-dialog').close();quoteToInvoice=null;});
    $('invoice-tax-treatment').addEventListener('change',updateInvoiceTaxTreatmentFields);
    $('open-invoice-dialog').addEventListener('click',()=>{const quote=$('invoice-source-quote').selectedOptions[0]?._quote;if(quote)openInvoiceDialog(quote);});
    await loadInvoices();await loadAvailableQuotes();
  }catch{$('invoice-history').textContent=data?.app_settings?.language==='en'?'Invoice history is unavailable.':'Historique des factures indisponible.';}
}

const refreshButtonText = (busy=false) => data?.app_settings?.language==='en' ? (busy?'Refreshing…':'Refresh rates') : (busy?'Actualisation…':'Actualiser les tarifs');

async function refresh() {
  $('refresh-button').disabled = true; $('refresh-button').textContent = refreshButtonText(true);
  try {
    const response = await fetch('/api/refresh', {method:'POST'}), queued=await response.json();
    if (!response.ok) throw new Error(queued.detail||'Actualisation impossible');
    setSourceHealth('Actualisation en cours…','loading'); pollRefreshJob(queued.job_id);
  }
  catch {
    setSourceHealth('Échec de l’actualisation','error');
    $('refresh-button').disabled = false; $('refresh-button').textContent = refreshButtonText();
  }
}

function pollRefreshJob(jobId) {
  let tries=0;
  const id=setInterval(async()=>{
    tries++;
    try{
      const response=await fetch(`/api/jobs/${encodeURIComponent(jobId)}`),job=await response.json();
      if(!response.ok)throw new Error(job.detail||'Impossible de suivre l’actualisation.');
      if(job.status==='finished'){
        data=await (await fetch('/api/bootstrap')).json();
        renderCatalogStatuses();fillRegions();fillMaterials();paintFreshness();await calculateNow();
        $('refresh-button').disabled=false;$('refresh-button').textContent=refreshButtonText();clearInterval(id);
      }else if(['failed','stopped','canceled'].includes(job.status)){
        setSourceHealth('Échec de l’actualisation','error');
        $('refresh-button').disabled=false;$('refresh-button').textContent=refreshButtonText();clearInterval(id);
      }else if(tries>240){
        setSourceHealth('Actualisation en cours…','loading');
        $('refresh-button').disabled=false;$('refresh-button').textContent=refreshButtonText();clearInterval(id);
      }
    }catch(error){
      setSourceHealth(error.message,'error');$('refresh-button').disabled=false;$('refresh-button').textContent=refreshButtonText();clearInterval(id);
    }
  },2500);
}

function pollBootstrap() {
  let tries = 0; let targetId = data.refresh_log?.[0]?.id || null; let sawNewRun = false;
  const watchingCurrentRun = data.refresh_log?.[0]?.status === 'running';
  const id = setInterval(async () => {
    tries++;
    try {
      const fresh = await (await fetch('/api/bootstrap')).json();
      const latest = fresh.refresh_log?.[0];
      if (latest?.id && latest.id !== targetId) { targetId = latest.id; sawNewRun = true; }
      data = fresh; renderCatalogStatuses();
      if ((sawNewRun || (watchingCurrentRun && latest?.id === targetId)) && latest && latest.status !== 'running') {
        fillRegions(); fillMaterials(); paintFreshness(); await calculateNow();
        $('refresh-button').disabled = false; $('refresh-button').textContent = refreshButtonText(); clearInterval(id);
      } else if (!sawNewRun && latest?.status === 'running') {
        renderCatalogStatuses();
      } else if (!watchingCurrentRun && !sawNewRun) {
        $('refresh-button').disabled = false; $('refresh-button').textContent = refreshButtonText(); clearInterval(id);
      } else if (tries > 240) {
        $('refresh-button').disabled = false; $('refresh-button').textContent = refreshButtonText(); clearInterval(id);
      }
    } catch { if (tries > 240) clearInterval(id); }
  }, 2500);
}

async function createQuote(sendByEmail = false) {
  const english=data.app_settings.language==='en';
  const recipient=$('client-email').value.trim();const shouldSendEmail=sendByEmail&&Boolean(recipient);
  const button = sendByEmail ? $('quote-send-button') : $('quote-button'); button.disabled = true;$('quote-status').classList.remove('quote-status-error'); $('quote-status').textContent = english?(shouldSendEmail?'Creating quote and sending…':'Creating PDF…'):(shouldSendEmail ? 'Création du devis et envoi…' : 'Création du PDF…');
  try {
    const inputs = payload();
    const validateStockSelections=shouldValidateStockSelections();
    if(validateStockSelections){
      const incompleteStockRow = [...document.querySelectorAll('#materials-body tr')].some(row =>
        row.querySelector('.brand-select')?.value === STOCK_CATALOG_VALUE
        && Number(row.querySelector('.material-model_g')?.value || 0) + Number(row.querySelector('.material-support_g')?.value || 0) > 0
        && !row.querySelector('.stock-filament-select')?.value
        && !(row.dataset.archivedTigerSpool==='true'&&row.dataset.archivedTigerPriceEdited==='true'&&row.querySelector('.material-override_price')?.value.trim()!==''));
      if (incompleteStockRow) throw new Error(english?'Select a saved stock spool for every non-empty stock line.':'Sélectionnez une bobine enregistrée pour chaque ligne de stock utilisée.');
      const missingTigerPrice=[...document.querySelectorAll('#materials-body tr')].some(row=>{
        const spool=stockOptions.find(item=>item.id===row.querySelector('.stock-filament-select')?.value);
        return spool?.external_source==='tigersystem'&&spool.purchase_cost_eur==null&&!row.querySelector('.material-override_price')?.value.trim();
      });
      if(missingTigerPrice)throw new Error(english?'Enter an override price per kg for the selected TigerSystem spool.':'Saisissez un prix forcé au kg pour la bobine TigerSystem sélectionnée.');
    }
    if (currencyCode()!=='EUR'&&!data.currency_rates?.rates?.[currencyCode()]) throw new Error(english?'ECB exchange rates are unavailable. Refresh the sources first.':'Les taux BCE sont indisponibles. Actualisez les sources avant ce devis.');
    if (inputs.region === 'Personnel' && inputs.electricity_rate === null) throw new Error(english?'Configure the personal electricity rate in Settings.':'Configurez le tarif électrique personnel dans les paramètres.');
    if (recipient && !$('client-email').checkValidity()) throw new Error(english?'Enter a valid customer email address.':'Saisissez une adresse e-mail client valide.');
    const quotePayload={inputs,client:{name:$('client-name').value,email:recipient,validity:$('quote-validity').value},description:$('project-description').value,
      preserve_calculation:!validateStockSelections};
    const response = await fetch(editingQuoteId?`/api/quotes/${encodeURIComponent(editingQuoteId)}`:'/api/quotes', {method:editingQuoteId?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(quotePayload)});
    const result = await response.json(); if (!response.ok) throw new Error(localizedAppError(result.detail || 'Impossible de générer le devis.'));
    $('quote-status').textContent = english?`Quote ${result.number} · version ${result.version||1} saved.`:`Devis ${result.number} · version ${result.version||1} enregistré.`;
    if (shouldSendEmail) {
      const sent = await sendQuote(result.id, recipient); $('quote-status').textContent = sent.message;
    } else {
      window.open(result.pdf_url, '_blank', 'noopener');
      if(sendByEmail)$('quote-status').textContent=english?'Quote saved. No email was sent because no address was provided.':"Devis enregistré. Aucun e-mail n’a été envoyé car aucune adresse n’a été renseignée.";
    }
    if($('quote-history'))await loadQuotes();
    if(editingQuoteId) resetNewQuote();
  } catch (error) { $('quote-status').textContent = localizedAppError(error.message);if(error.deliveryId)addEmailRetry($('quote-status'),error.deliveryId,english,error.uncertain); }
  finally { button.disabled = false; }
}

async function sendQuote(id, recipient) {
  const response = await fetch(`/api/quotes/${encodeURIComponent(id)}/email`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({recipient})});
  const result = await response.json(); if (!response.ok) throw new Error(localizedAppError(result.detail || 'Impossible d’envoyer le devis.'));
  return waitForEmailDelivery(result.delivery_id);
}

async function waitForEmailDelivery(deliveryId) {
  const english=data.app_settings?.language==='en';
  for(let attempt=0;attempt<120;attempt++){
    const response=await fetch(`/api/email-deliveries/${encodeURIComponent(deliveryId)}`,{cache:'no-store'});
    const state=await response.json();if(!response.ok)throw new Error(state.detail||'Impossible de suivre l’envoi.');
    if(state.status==='sent')return {status:'sent',message:english?'Email sent successfully.':'E-mail envoyé avec succès.'};
    if(state.status==='failed'){
      const error=new Error(state.error|| (english?'Email delivery failed.':'Échec de l’envoi e-mail.'));
      error.deliveryId=deliveryId;throw error;
    }
    if(state.status==='uncertain'){const error=new Error(state.error|| (english?'Email status is uncertain. Check the SMTP sent folder before resending.':'État de l’envoi incertain. Vérifiez la boîte d’envoi SMTP avant une nouvelle tentative.'));error.deliveryId=deliveryId;error.uncertain=true;throw error;}
    await new Promise(resolve=>setTimeout(resolve,1500));
  }
  throw new Error(english?'Email remains queued; check its status later.':'L’e-mail est toujours en file ; vérifiez son état plus tard.');
}

function addEmailRetry(host,deliveryId,english,confirmUncertain=false){
  window.radisRefreshEmailDeliveryBadges?.();
  const retry=document.createElement('button');retry.type='button';retry.className='button button-light';retry.textContent=confirmUncertain?(english?'Retry after checking SMTP':'Relancer après vérification SMTP'):(english?'Retry email':'Relancer l’e-mail');
  retry.onclick=async()=>{if(confirmUncertain&&!window.confirm(english?'Confirm that you checked the SMTP sent folder and this message was not delivered?':'Confirmez-vous avoir vérifié la boîte d’envoi SMTP et constaté que le message n’a pas été envoyé ?'))return;retry.disabled=true;try{const response=await fetch(`/api/email-deliveries/${encodeURIComponent(deliveryId)}/retry`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm_uncertain:confirmUncertain})}),result=await response.json();if(!response.ok)throw new Error(result.detail||'Relance impossible.');host.textContent=english?'Retry queued…':'Nouvel essai placé en file…';const sent=await waitForEmailDelivery(deliveryId);host.textContent=sent.message;}catch(error){host.textContent=error.message;if(error.deliveryId)retry.disabled=false;}finally{if(!retry.disabled)host.append(' ',retry);}};
  host.append(' ',retry);
}

document.addEventListener('DOMContentLoaded', () => {
  const page=document.body.dataset.page;
  if(page==='quotes')initQuotes();else if(page==='invoices')initInvoices();else initCalculator();
});
