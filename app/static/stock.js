const $ = id => document.getElementById(id);
let inventory = {filaments: [], materials: [], categories: [], catalog: [], movements: [], language: 'fr'};
let pendingImportFile = null;
let editingStock = null;
let resetFilamentSearchAfterScan = false;
const selectedFilaments = new Set();
let filamentPrintQueueRunning=false;
let filamentDirectPrintRunning=false;
const MAX_FILAMENT_PRINT_QUEUE=200;
const stockPageSize=25;
let filamentPage=1,materialPage=1,historyPage=1;
const tr = (fr, en) => inventory.language === 'en' ? en : fr;
const locale = () => inventory.language === 'en' ? 'en-GB' : 'fr-BE';
const money = (amount, currency = 'EUR') => new Intl.NumberFormat(locale(), {style: 'currency', currency}).format(Number(amount || 0));
function localizedStockError(message){
  if(inventory.language!=='en')return message;
  const duplicate=message.match(/^Le Lot \/ ID « (.+) » est déjà utilisé\..*$/);
  if(duplicate)return `Lot / ID “${duplicate[1]}” is already in use. Choose another or leave the field blank to generate one.`;
  const bulkLimit=message.match(/^Sélectionnez entre 1 et ([\d ]+) bobines\.$/);
  if(bulkLimit)return `Select between 1 and ${bulkLimit[1]} spools.`;
  const printLimit=message.match(/^Sélectionnez entre 1 et ([\d ]+) bobines pour l’impression\.$/);
  if(printLimit)return `Select between 1 and ${printLimit[1]} spools to print.`;
  const translations={
    'Ce Lot / ID de bobine est déjà utilisé.':'This spool Lot / ID is already in use.',
    'Impossible de générer un identifiant de bobine unique.':'Could not generate a unique spool ID.',
    'Le poids restant ne peut pas dépasser le poids initial.':'Remaining weight cannot exceed initial weight.',
    'La sélection contient un identifiant de bobine invalide.':'The selection contains an invalid spool ID.',
    'La sélection contient des identifiants en double.':'The selection contains duplicate IDs.',
    'Une ou plusieurs bobines sélectionnées sont introuvables.':'One or more selected spools could not be found.',
    'Cette catégorie existe déjà.':'This category already exists.','Catégorie introuvable.':'Category not found.',
    'Nom de fichier invalide.':'Invalid filename.','Devise d’import non prise en charge.':'Import currency is not supported.',
    'Le fichier dépasse la limite de 10 Mo.':'The file exceeds the 10 MB limit.','Formats disponibles : radis, spoolman ou inventree.':'Available formats: RADIS, Spoolman or InvenTree.',
    'L’imprimante doit être sur une adresse IPv4 privée.':'The printer must use a private IPv4 address.','L’adresse de l’imprimante doit être une IPv4 privée.':'The printer address must be a private IPv4 address.','Modèle ou format d’étiquette non pris en charge.':'Unsupported printer model or label format.','Connexion à l’imprimante impossible sur le port TCP 9100.':'Could not connect to the printer on TCP port 9100.','Service d’impression indisponible. Vérifiez que le service Brother est démarré dans Docker.':'Printing service is unavailable. Check that the Brother service is running in Docker.',
    'Configurez et activez l’imprimante Brother dans Paramètres.':'Configure and enable the Brother printer in Settings.','Configurez et activez l’imprimante QR dans Paramètres.':'Configure and enable the QR printer in Settings.','Configurez et activez l’imprimante descriptive dans Paramètres.':'Configure and enable the description printer in Settings.','Configurez d’abord le domaine HTTPS public pour créer une étiquette QR utilisable.':'Set the public HTTPS domain first to create a usable QR label.','L’imprimante n’a pas accepté l’étiquette.':'The printer did not accept the label.','La file du worker est indisponible; impression non lancée.':'The worker queue is unavailable; printing was not started.','Erreur inattendue pendant l’impression; vérifiez l’imprimante avant de relancer.':'Unexpected printing error; check the printer before trying again.',
    'Bobine introuvable.':'Spool not found.','Matériel introuvable.':'Item not found.','Type de stock inconnu.':'Unknown stock type.',
    'Type de mouvement non pris en charge.':'Unsupported stock movement type.','L’ajustement doit être différent de zéro.':'The adjustment must not be zero.',
    'Créez une ligne par bobine pour suivre séparément son lot, son poids et son prix d’achat.':'Create one row per spool to track its lot, weight and purchase price separately.',
    'Élément de stock introuvable.':'Stock item not found.','Le stock disponible est insuffisant pour cette sortie.':'Not enough stock is available for this issue.',
    'Sélectionnez un devis ou une facture valide.':'Select a valid quote or invoice.','Document introuvable.':'Document not found.',
    'Ce document ne réserve aucune bobine du stock.':'This document does not use any saved stock spools.',
    'La consommation de ce document a déjà été enregistrée.':'Stock consumption for this document has already been recorded.',
    'Enregistrez d’abord le changement d’unité, puis corrigez la quantité séparément pour conserver un historique cohérent.':'Save the unit change first, then adjust the quantity separately to keep the history consistent.',
    'Le fichier ne contient pas d’en-têtes exploitables.':'The file has no usable headers.','Le classeur XLSX est invalide ou illisible.':'The XLSX workbook is invalid or unreadable.',
    'Le champ quantité initiale doit être un nombre entier.':'Initial quantity must be a whole number.','Le champ seuil minimum doit être un nombre entier.':'Minimum threshold must be a whole number.',
    'La première feuille ne contient pas d’en-têtes exploitables.':'The first sheet has no usable headers.','Le fichier JSON est invalide.':'The JSON file is invalid.',
    'Le JSON doit contenir une liste de bobines (spools).':'The JSON must contain a list of spools.','Formats acceptés : CSV, TSV, XLSX ou JSON.':'Supported formats: CSV, TSV, XLSX or JSON.',
    'Un poids de bobine dépasse 100 000 g; corrigez la valeur avant l’import.':'A spool weight exceeds 100,000 g; correct it before importing.',
    'Un prix dépasse 1 000 000 EUR; corrigez la valeur avant l’import.':'A price exceeds EUR 1,000,000; correct it before importing.',
    'Une ligne dépasse 100 bobines; réduisez la quantité avant l’import.':'A row contains more than 100 spools; reduce its quantity before importing.',
    'Aucune bobine exploitable n’a été trouvée dans le fichier.':'No usable spools were found in the file.',
    'Le stock TigerSystem est en lecture seule depuis RADIS.':'TigerSystem stock is read-only in RADIS.','Cette fonction est disponible uniquement avec le stock local RADIS.':'This function is available only with RADIS local stock.',
    'Cette fonction concerne uniquement les filaments locaux; les matériels restent gérés dans RADIS.':'This function applies only to local filaments; materials remain managed in RADIS.','TigerSystem gère les filaments en lecture seule; seules les opérations sur le stock matériel local sont disponibles.':'TigerSystem filaments are read-only; only operations on local materials are available.',
    'TigerSystem est injoignable. Vérifiez l’accès Internet du container.':'TigerSystem is unreachable. Check the container’s internet access.','TigerSystem limite temporairement les requêtes. Réessayez dans quelques instants.':'TigerSystem is temporarily rate limiting requests. Try again shortly.','Un service TigerSystem est temporairement indisponible.':'A TigerSystem service is temporarily unavailable.',
    'Connexion TigerSystem refusée. Vérifiez l’adresse e-mail et le mot de passe.':'TigerSystem sign-in was refused. Check the email address and password.','TigerSystem refuse l’accès à cet inventaire. Vérifiez le compte et ses droits de lecture.':'TigerSystem refused access to this inventory. Check the account and its read permissions.','La session TigerSystem a expiré; reconnectez le compte dans les paramètres.':'The TigerSystem session expired; reconnect the account in Settings.'
  };
  const rowLimit=message.match(/^Le fichier dépasse la limite de (\d+) lignes\.$/);
  if(rowLimit)return `The file exceeds the ${rowLimit[1]} row limit.`;
  const spoolLimit=message.match(/^L’import dépasse la limite de (\d+) bobines après décomposition des quantités\.$/);
  if(spoolLimit)return `The import exceeds the limit of ${spoolLimit[1]} spools after splitting quantities.`;
  return translations[message]||window.radisTranslateAuthError?.(message,'en')||message;
}

function translateStock() {
  if (inventory.language !== 'en') return;
  document.documentElement.lang = 'en';
  const map = {
    'GESTION STOCK':'STOCK MANAGEMENT','Bobines, consommables, emplacements et mouvements d’inventaire.':'Spools, consumables, locations and inventory movements.',
    'Filaments':'Filaments','Matériels':'Materials','Historique':'History','Ajouter une bobine':'Add a spool',
    'Chaque bobine reste suivie séparément avec son lot, son poids restant et son emplacement.':'Each spool is tracked separately by lot, remaining weight and location.',
    'Catalogue / produit':'Catalogue / product','Rechercher ou saisir un filament':'Search for or enter a filament','Marque':'Brand','Matière':'Material','Couleur':'Color','Poids initial (g)':'Initial weight (g)','Les formats supérieurs à 1 kg sont acceptés (maximum 100 kg).':'Spools above 1 kg are supported (maximum 100 kg).','Mode du seuil d’alerte':'Alert threshold mode','Poids restant par bobine':'Remaining weight per spool','Poids total de la matière':'Total weight for this material','Seuil d’alerte (g)':'Alert threshold (g)','Activer l’alerte de stock bas':'Enable low-stock alert','Le mode « poids total » produit une alerte unique par matière. Si plusieurs entrées définissent ce mode pour une même matière, le seuil le plus élevé est retenu.':'Total-weight mode creates one alert per material. If several rows use this mode for the same material, the highest threshold applies.','Alerter quand le stock atteint le seuil minimum':'Alert when stock reaches the minimum threshold.',
    'Prix d’achat total (€)':'Total purchase price (€)','Emplacement':'Location','Lot / ID bobine':'Lot / spool ID','Lot / ID bobine (facultatif)':'Lot / spool ID (optional)','Laissez vide pour générer un ID unique.':'Leave blank to generate a unique ID.','Notes':'Notes','Enregistrer la bobine':'Save spool',
    'Bobines disponibles':'Available spools','Recherchez et filtrez votre inventaire; chaque ligne représente une bobine.':'Search and filter inventory; each row is one spool.',
    'Rechercher une bobine':'Search spools','Scannez ici le code 128 de l’étiquette (lecteur configuré pour envoyer Entrée) pour ouvrir la fiche.':'Scan the Code 128 label here (configure the scanner to send Enter) to open the spool details.','Marque':'Brand','Matière':'Material','Toutes':'All','Tous':'All','Emplacement':'Location','Bobine':'Spool','Poids restant':'Remaining weight','Coût d’achat':'Purchase cost','Lot / ID':'Lot / ID','Actions':'Actions',
    'Importer / exporter le stock de filaments':'Import / export filament stock','Importez les exports InvenTree ou Spoolman, puis téléchargez un CSV compatible.':'Import InvenTree or Spoolman exports, then download a compatible CSV.',
    'Fichier CSV, TSV, XLSX ou JSON':'CSV, TSV, XLSX or JSON file','Poids par défaut si absent (g)':'Default weight if missing (g)','Devise des prix sans devise':'Price currency when unspecified','Analyser le fichier':'Preview file','Importer les bobines':'Import spools',
    'Format d’export':'Export format','RADIS CSV — complet':'RADIS CSV — full','Spoolman CSV':'Spoolman CSV','InvenTree CSV':'InvenTree CSV','Exporter le stock':'Export stock',
    'Le CSV RADIS est un export d’inventaire, pas une sauvegarde complète : il ne contient ni les seuils d’alerte ni l’historique des mouvements. Pour une restauration complète, sauvegardez PostgreSQL et les volumes Docker RADIS.':'RADIS CSV is an inventory export, not a full backup: it does not include alert thresholds or movement history. For a full restore, back up PostgreSQL and the RADIS Docker volumes.',
    'Déduire une consommation liée à un document':'Deduct stock for a document','Les devis/factures ne retirent pas le stock automatiquement. Validez la sortie quand la fabrication est réellement effectuée.':'Quotes and invoices do not deduct stock automatically. Confirm the stock issue when production is complete.',
    'Devis ou facture avec une bobine liée':'Quote or invoice linked to a spool','Déduire la matière consommée':'Deduct consumed material','Ajouter un matériel':'Add an item',
    'Buses, plateaux, accessoires, huile et pièces d’entretien ou de réparation.':'Nozzles, build plates, accessories, oil and maintenance or repair parts.','Nom':'Name','Catégorie':'Category','Sans catégorie':'Uncategorized',
    'Saisie libre; les suggestions viennent des matériels déjà enregistrés.':'Free text; suggestions come from items already in stock.','Quantité initiale':'Initial quantity','Unité':'Unit','Seuil minimum':'Minimum threshold','Prix unitaire (€)':'Unit price (€)','Enregistrer le matériel':'Save item',
    'Catégories':'Categories','Supprimer une catégorie laisse les matériels concernés sans catégorie.':'Deleting a category leaves its items uncategorized.','Nouvelle catégorie':'New category','Ajouter une catégorie':'Add category',
    'Matériels et consommables':'Materials and consumables','Rechercher un matériel':'Search materials','Matériel':'Item','Stock':'Stock','Seuil':'Threshold','Prix / unité':'Price / unit',
    'Historique de stock':'Stock history','Filtrez les mouvements par élément, catégorie de stock et type de mouvement.':'Filter movements by stock item and movement type.','Rechercher':'Search','Type d’élément':'Item type','Mouvement':'Movement','Date':'Date','Élément':'Item','Quantité':'Quantity','Référence':'Reference','Réf. fabricant':'Manufacturer reference','Réf. fabricant / SKU':'Manufacturer reference / SKU','SKU':'SKU','Auteur':'User',
    'File d’impression':'Print queue','Masquer':'Dismiss','La progression indique les instructions acceptées par le service d’impression; l’imprimante ne confirme pas la sortie physique des étiquettes.':'Progress shows print instructions accepted by the print service; the printer does not confirm physical label output.',
    'Filament':'Filament','Achat':'Purchase','Consommation':'Consumption','Ajustement':'Adjustment','Projet par RADIS Laboratory':'Project by RADIS Laboratory','Les tarifs catalogues restent des estimations; vérifiez le prix final auprès du fournisseur.':'Catalogue prices are estimates; verify the final price with the supplier.',
    'Enregistrer':'Save','Modifier les détails':'Edit details','Détails':'Details','Renommer':'Rename','Correction':'Adjust','Supprimer':'Delete','Sortie':'Consume','Sélectionner…':'Select…','Matériel ajouté.':'Item added.','Bobine ajoutée.':'Spool added.','Le SKU enregistré sert de référence fabricant.':'The saved SKU is used as the manufacturer reference.','Fermer':'Close',
    'Lot / ID source':'Source Lot / ID','Modifier le stock':'Edit stock','Modifier la bobine':'Edit spool','Modifier le matériel':'Edit item','Enregistrer les modifications':'Save changes','Annuler':'Cancel','Poids restant (g)':'Remaining weight (g)','Catégorie':'Category','Quantité':'Quantity','Seuil minimum':'Minimum threshold','Prix unitaire (€)':'Unit price (€)','Sans catégorie':'Uncategorized','Le poids restant ne peut pas dépasser le poids initial.':'Remaining weight cannot exceed initial weight.'
  };
  Object.assign(map, {'Imprimer QR':'Print QR','Imprimer descriptif':'Print details','Étiquette envoyée à l’imprimante.':'Label sent to printer.','Instructions envoyées. L’imprimante ne fournit pas de confirmation d’impression.':'Print instructions sent. The printer does not report when physical printing is complete.','Service d’impression indisponible. Vérifiez que le service Brother est démarré dans Docker.':'Printing service is unavailable. Check that the Brother service is running in Docker.','Connexion à l’imprimante impossible sur le port TCP 9100.':'Could not connect to the printer on TCP port 9100.'});
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.__stockFr === undefined) node.__stockFr = node.nodeValue;
    const original = node.__stockFr.trim();
    if (map[original]) node.nodeValue = node.__stockFr.replace(original, map[original]);
  }
  const placeholders = {'Rechercher ou saisir un filament':'Search for or enter a filament','Étagère A · bac 2':'Shelf A · bin 2','Marque, matière, couleur, lot…':'Brand, material, color, lot…'};
  document.querySelectorAll('input[placeholder]').forEach(input => {const original=input.dataset.stockFrPlaceholder||input.placeholder;input.dataset.stockFrPlaceholder=original;if(placeholders[original])input.placeholder=placeholders[original];});
  const attributes={'Résumé du stock de filaments':'Filament stock summary','Étagère A · bac 2':'Shelf A · bin 2','Marque, matière, couleur, lot…':'Brand, material, color, lot…','Fermer':'Close','Logo':'Logo','Progression de l’impression':'Print progress'};
  for(const node of document.querySelectorAll('[title],[aria-label],[alt]'))for(const attribute of ['title','aria-label','alt'])if(node.hasAttribute(attribute)){const original=node.getAttribute(attribute);if(attributes[original])node.setAttribute(attribute,attributes[original]);}
}

async function api(url, method = 'GET', body) {
  const response = await fetch(url, {method, headers: body ? {'Content-Type': 'application/json'} : undefined, body: body ? JSON.stringify(body) : undefined});
  const result = await response.json();
  if (!response.ok) {const error=new Error(localizedStockError(result.detail || 'Request failed.'));error.status=response.status;throw error;}
  return result;
}
function setStatus(message, error = false) { $('stock-status').textContent = message; $('stock-status').classList.toggle('error', error); }
function parseStockNumber(value) {
  const text=String(value??'').trim();
  if(!/^[+-]?\d+(?:[.,]\d+)?$/.test(text))return NaN;
  const number=Number(text.replace(',','.'));
  return Number.isFinite(number)?number:NaN;
}
function promptStockNumber(message, initialValue, rule='positive') {
  const raw=window.prompt(message,initialValue);
  if(raw===null)return null;
  const number=parseStockNumber(raw);
  if(!Number.isFinite(number)){
    setStatus(tr('Saisissez un nombre valide, par exemple 0,5.','Enter a valid number, for example 0.5.'),true);
    return undefined;
  }
  if(rule==='positive'&&number<=0){setStatus(tr('La quantité doit être supérieure à zéro.','Quantity must be greater than zero.'),true);return undefined;}
  if(rule==='nonzero'&&number===0){setStatus(tr('L’ajustement doit être différent de zéro.','The adjustment must not be zero.'),true);return undefined;}
  if(rule==='nonnegative'&&number<0){setStatus(tr('Le coût total doit être positif ou nul.','Total cost must be zero or greater.'),true);return undefined;}
  return number;
}
function makeButton(label, cls = 'history-link') { const button=document.createElement('button');button.type='button';button.className=cls;button.textContent=label;return button; }
function input(value, type = 'text', step = '') { const element=document.createElement('input');element.value=value??'';element.type=type;if(type==='number'){element.min='0';if(step)element.step=step;}return element; }
function cellText(row, value) { const cell=document.createElement('td');cell.textContent=value??'';row.append(cell);return cell; }
function emptyRow(host, columns, message) { const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=columns;cell.className='stock-empty';cell.textContent=message;row.append(cell);host.append(row); }
function renderStockPager(id,count,currentPage,onPage){
  const host=$(id),pages=Math.max(1,Math.ceil(count/stockPageSize));currentPage=Math.min(Math.max(1,currentPage),pages);host.replaceChildren();host.hidden=count===0;
  const previous=makeButton(tr('Précédent','Previous'),'button button-light');previous.disabled=currentPage<=1;previous.onclick=()=>onPage(currentPage-1);
  const label=document.createElement('span');label.textContent=tr(`Page ${currentPage} sur ${pages}`,`Page ${currentPage} of ${pages}`);
  const next=makeButton(tr('Suivant','Next'),'button button-light');next.disabled=currentPage>=pages;next.onclick=()=>onPage(currentPage+1);
  host.append(previous,label,next);return currentPage;
}
function renderFilamentSelection(pageItems){
  const count=selectedFilaments.size,panel=$('filament-bulk-actions'),selectPage=$('filament-select-page');
  if(inventory.filaments_read_only){selectedFilaments.clear();panel.hidden=true;panel.classList.add('hidden');selectPage.hidden=true;return;}
  selectPage.hidden=false;
  panel.classList.toggle('hidden',count===0);
  $('filament-selected-count').textContent=tr(`${count} bobine(s) sélectionnée(s).`,`${count} spool(s) selected.`);
  $('filament-clear-selection').textContent=tr('Effacer la sélection','Clear selection');
  $('filament-delete-selected').textContent=tr(`Supprimer la sélection (${count})`,`Delete selected (${count})`);
  $('filament-delete-selected').disabled=count===0||filamentPrintQueueRunning;
  $('filament-clear-selection').disabled=filamentPrintQueueRunning;
  const qrButton=$('filament-print-selected-qr'),descriptionButton=$('filament-print-selected-description');
  qrButton.hidden=!inventory.label_printer?.qr_enabled;qrButton.textContent=tr(`Imprimer les QR (${count})`,`Print QR labels (${count})`);qrButton.disabled=count===0||filamentPrintQueueRunning||filamentDirectPrintRunning;
  descriptionButton.hidden=!inventory.label_printer?.description_enabled;descriptionButton.textContent=tr(`Imprimer les descriptifs (${count})`,`Print descriptions (${count})`);descriptionButton.disabled=count===0||filamentPrintQueueRunning||filamentDirectPrintRunning;
  const selectedOnPage=pageItems.filter(item=>selectedFilaments.has(item.id)).length;
  selectPage.checked=pageItems.length>0&&selectedOnPage===pageItems.length;
  selectPage.indeterminate=selectedOnPage>0&&selectedOnPage<pageItems.length;
  selectPage.disabled=pageItems.length===0||filamentPrintQueueRunning;
  selectPage.setAttribute('aria-label',tr('Sélectionner toutes les bobines de la page','Select all spools on this page'));
  for(const button of document.querySelectorAll('.stock-print-direct'))button.disabled=filamentPrintQueueRunning||filamentDirectPrintRunning;
  for(const button of document.querySelectorAll('.stock-print-delete'))button.disabled=filamentPrintQueueRunning;
}
function addEditorField(host,key,label,value,{type='text',step='',min='',max='',required=false,wide=false,options=null}={}){
  const wrapper=document.createElement('label');if(wide)wrapper.className='stock-wide';wrapper.append(document.createTextNode(label));
  let control;
  if(options){control=document.createElement('select');for(const [optionLabel,optionValue] of options)control.add(new Option(optionLabel,optionValue));control.value=value||'';}
  else{control=document.createElement('input');control.type=type;if(type==='checkbox')control.checked=Boolean(value);else control.value=value??'';if(step)control.step=step;if(min!=='')control.min=min;if(max!=='')control.max=max;}
  control.dataset.stockField=key;if(required)control.required=true;wrapper.append(control);host.append(wrapper);return control;
}
function openStockEditor(type,item){
  editingStock={type,item};const fields=$('stock-edit-fields');fields.replaceChildren();$('stock-edit-error').textContent='';
  $('stock-edit-kind').textContent=type==='filament'?tr('Bobine de filament','Filament spool'):tr('Matériel et consommable','Material and consumable');
  $('stock-edit-title').textContent=type==='filament'?tr('Modifier la bobine','Edit spool'):tr('Modifier le matériel','Edit item');
  if(type==='filament'){
    addEditorField(fields,'brand',tr('Marque','Brand'),item.brand,{max:120});
    addEditorField(fields,'material',tr('Matière','Material'),item.material,{max:160,required:true});
    addEditorField(fields,'color',tr('Couleur','Color'),item.color,{max:120});
    addEditorField(fields,'sku','SKU',item.sku,{max:120});
    addEditorField(fields,'initial_weight_g',tr('Poids initial (g)','Initial weight (g)'),item.initial_weight_g,{type:'number',min:'0.1',max:'100000',step:'0.1',required:true});
    addEditorField(fields,'remaining_weight_g',tr('Poids restant (g)','Remaining weight (g)'),item.remaining_weight_g,{type:'number',min:'0',max:'100000',step:'0.1',required:true});
    addEditorField(fields,'purchase_cost_eur',tr('Prix d’achat total (€)','Total purchase price (€)'),item.purchase_cost_eur,{type:'number',min:'0',step:'0.01'});
    addEditorField(fields,'location',tr('Emplacement','Location'),item.location,{max:120});
    addEditorField(fields,'lot_code',tr('Lot / ID bobine','Lot / spool ID'),item.lot_code,{max:120});
    addEditorField(fields,'low_stock_alert_mode',tr('Mode du seuil d’alerte','Alert threshold mode'),item.low_stock_alert_mode||'spool',{options:[[tr('Poids restant par bobine','Remaining weight per spool'),'spool'],[tr('Poids total de la matière','Total weight for this material'),'material']]});
    addEditorField(fields,'low_stock_alert_threshold_g',tr('Seuil d’alerte (g)','Alert threshold (g)'),item.low_stock_alert_threshold_g||0,{type:'number',min:'0',max:'100000',step:'0.1'});
    addEditorField(fields,'low_stock_alert_enabled',tr('Activer l’alerte de stock bas','Enable low stock alert'),item.low_stock_alert_enabled,{type:'checkbox'});
    addEditorField(fields,'notes',tr('Notes','Notes'),item.notes,{max:2000,wide:true});
  }else{
    addEditorField(fields,'name',tr('Nom','Name'),item.name,{max:160,required:true});
    addEditorField(fields,'category',tr('Catégorie','Category'),item.category,{options:[[tr('Sans catégorie','Uncategorized'),''],...inventory.categories.map(category=>[category.name,category.name])]});
    addEditorField(fields,'quantity',tr('Quantité','Quantity'),item.quantity,{type:'number',min:'0',max:'1000000000',step:'0.001',required:true});
    addEditorField(fields,'unit',tr('Unité','Unit'),item.unit,{max:32,required:true});
    addEditorField(fields,'minimum_quantity',tr('Seuil minimum','Minimum threshold'),item.minimum_quantity,{type:'number',min:'0',max:'1000000000',step:'1'});
    addEditorField(fields,'low_stock_alert_enabled',tr('Alerter quand le stock atteint le seuil minimum','Alert when stock reaches the minimum threshold'),item.low_stock_alert_enabled,{type:'checkbox'});
    addEditorField(fields,'unit_cost_eur',tr('Prix unitaire (€)','Unit price (€)'),item.unit_cost_eur,{type:'number',min:'0',max:'1000000',step:'0.01'});
    addEditorField(fields,'location',tr('Emplacement','Location'),item.location,{max:120});
    addEditorField(fields,'sku',tr('Réf. fabricant / SKU','Manufacturer reference / SKU'),item.sku,{max:120});
    addEditorField(fields,'notes',tr('Notes','Notes'),item.notes,{max:2000,wide:true});
  }
  $('stock-edit-dialog').showModal();fields.querySelector('input,select')?.focus();
}

function stockTabs() {
  for (const button of document.querySelectorAll('[data-stock-tab]')) button.onclick=()=>{
    for (const item of document.querySelectorAll('[data-stock-tab]')) item.setAttribute('aria-selected',String(item===button));
    for (const panel of document.querySelectorAll('.stock-panel')) {const show=panel.id===`stock-panel-${button.dataset.stockTab}`;panel.hidden=!show;panel.classList.toggle('hidden',!show);}
  };
}
function configureStockSourceView(){
  const remote=Boolean(inventory.filaments_read_only),banner=$('stock-source-banner');
  banner.hidden=!remote;banner.classList.toggle('hidden',!remote);
  const sourceNotice=tr('Source des filaments : TigerSystem · lecture seule. Les matériels, catégories et leur historique restent gérés localement dans RADIS et sont modifiables dans les onglets correspondants. Les inventaires ne sont pas fusionnés. Le prix affiché, s’il existe, est le prix HT du produit défini dans TigerSystem, pas l’historique d’achat de cette bobine. Les devis n’entraînent aucune déduction du stock TigerSystem.','Filament source: TigerSystem · read-only. Materials, categories and their history remain local to RADIS and editable in their tabs. The inventories are not merged. If present, the price is the product’s pre-tax price from TigerSystem, not this spool’s purchase history. Quotes do not deduct TigerSystem stock.');
  const errorNotice=inventory.filament_error?tr(`Erreur de chargement des filaments : ${localizedStockError(inventory.filament_error)}`,`Could not load TigerSystem filaments: ${localizedStockError(inventory.filament_error)}`):'';
  banner.textContent=remote?[sourceNotice,errorNotice].filter(Boolean).join(' '):'';
  const purchaseHeader=document.querySelector('#stock-panel-filaments thead th:nth-child(3)');
  if(purchaseHeader){purchaseHeader.textContent=remote?tr('Prix produit HT','Product price excl. VAT'):(inventory.language==='en'?'Purchase cost':'Coût d’achat');purchaseHeader.title=remote?tr('Prix facultatif associé au produit dans TigerSystem; il peut être absent et ne représente pas un achat enregistré par bobine.','Optional product price from TigerSystem; may be absent and is not a recorded per-spool purchase price.'):'';}
  for(const id of ['stock-local-add-card','stock-import-export-card','stock-consume-card'])$(id).hidden=remote;
  const activeTab=document.querySelector('[data-stock-tab][aria-selected="true"]')?.dataset.stockTab||'filaments';
  for(const tab of document.querySelectorAll('[data-stock-tab]')){
    tab.hidden=false;tab.setAttribute('aria-selected',String(tab.dataset.stockTab===activeTab));
  }
  for(const panel of document.querySelectorAll('.stock-panel')){
    const active=panel.id===`stock-panel-${activeTab}`;
    panel.hidden=!active;panel.classList.toggle('hidden',!active);
  }
}
function renderFilamentStockSummary(){
  const summary=inventory.stock_summary,remote=inventory.source==='tigersystem';
  $('filament-summary-count-label').textContent=tr('Bobines','Spools');
  $('filament-summary-weight-label').textContent=tr('Poids restant','Remaining weight');
  $('filament-summary-value-label').textContent=remote?tr('Valeur estimée du stock (HT)','Estimated stock value (excl. VAT)'):tr('Valeur estimée du stock','Estimated stock value');
  if(!summary){
    $('filament-summary-count').textContent='—';
    $('filament-summary-weight').textContent='—';
    $('filament-summary-value').textContent='—';
    $('filament-summary-count-note').textContent=tr('Données indisponibles','Data unavailable');
    $('filament-summary-weight-note').textContent=remote?tr('TigerSystem indisponible','TigerSystem unavailable'):tr('Stock indisponible','Stock unavailable');
    $('filament-summary-value-note').textContent=inventory.stock_summary_error||tr('Valeur indisponible','Value unavailable');
    return;
  }
  $('filament-summary-count').textContent=Number(summary.spool_count||0).toLocaleString(locale());
  $('filament-summary-count-note').textContent=remote?tr('bobines TigerSystem','TigerSystem spools'):tr('bobines locales','local spools');
  $('filament-summary-weight').textContent=formatRemainingWeight(summary.remaining_weight_g);
  $('filament-summary-weight-note').textContent=tr('poids restant cumulé','total remaining weight');
  $('filament-summary-value').textContent=summary.unpriced_spool_count&&!Number(summary.estimated_value_eur)?'—':money(summary.estimated_value_eur,'EUR');
  const basis=remote?tr('Prix produit HT TigerSystem au prorata du poids restant.','TigerSystem product price excl. VAT, prorated by remaining weight.'):tr('Coût d’achat enregistré, au prorata du poids restant.','Recorded purchase cost, prorated by remaining weight.');
  const missing=Number(summary.unpriced_spool_count||0);
  $('filament-summary-value-note').textContent=missing?`${basis} ${tr(`Partielle : prix absent pour ${missing} bobine(s).`,`Partial: price missing for ${missing} spool(s).`)}`:basis;
}
function formatRemainingWeight(grams){
  const value=Number(grams);
  if(!Number.isFinite(value)||value<=0)return '0 g';
  if(value<0.000001)return `< ${Number(0.000001).toLocaleString(locale(),{minimumFractionDigits:6,maximumFractionDigits:6})} g`;
  if(value<10)return `${value.toLocaleString(locale(),{minimumFractionDigits:0,maximumFractionDigits:6})} g`;
  return `${(value/1000).toLocaleString(locale(),{minimumFractionDigits:2,maximumFractionDigits:3})} kg`;
}
function fillSelect(select, values, selected, allLabel, label = value => value) {
  const first=document.createElement('option');first.value='';first.textContent=allLabel;select.replaceChildren(first);
  for (const value of values) {const option=document.createElement('option');option.value=value;option.textContent=label(value);select.append(option);}
  select.value=values.includes(selected)?selected:'';
}
function refreshFilters() {
  fillSelect($('filament-brand-filter'),[...new Set(inventory.filaments.map(item=>item.brand).filter(Boolean))].sort(),$('filament-brand-filter').value,tr('Toutes','All'));
  fillSelect($('filament-material-filter'),[...new Set(inventory.filaments.map(item=>item.material).filter(Boolean))].sort(),$('filament-material-filter').value,tr('Toutes','All'));
  fillSelect($('filament-location-filter'),[...new Set(inventory.filaments.map(item=>item.location).filter(Boolean))].sort(),$('filament-location-filter').value,tr('Tous','All'));
  fillSelect($('material-location-filter'),[...new Set(inventory.materials.map(item=>item.location).filter(Boolean))].sort(),$('material-location-filter').value,tr('Tous','All'));
  const categoryFilter=$('material-category-filter'),categoryValue=categoryFilter.value;
  const categoryOptions=[...inventory.categories].sort((a,b)=>a.name.localeCompare(b.name,locale()));
  categoryFilter.replaceChildren(new Option(tr('Toutes','All'),''),new Option(tr('Sans catégorie','Uncategorized'),'__none__'));
  for(const category of categoryOptions)categoryFilter.add(new Option(category.name,category.name));
  categoryFilter.value=[...categoryOptions.map(category=>category.name),'','__none__'].includes(categoryValue)?categoryValue:'';
  const formCategory=$('material-category'),formValue=formCategory.value;
  formCategory.replaceChildren(new Option(tr('Sans catégorie','Uncategorized'),''));
  for(const category of categoryOptions)formCategory.add(new Option(category.name,category.name));
  formCategory.value=categoryOptions.some(category=>category.name===formValue)?formValue:'';
}
function catalogDatalist() {
  const filament=$('filament-catalog-options'),material=$('material-existing-options');filament.replaceChildren();material.replaceChildren();
  for(const product of inventory.catalog||[]){
    const label=[product.material,product.color,product.product,product.sku].filter(Boolean).join(' · ');
    const option=document.createElement('option');option.value=label;filament.append(option);
  }
  const existingNames=new Map();
  for(const item of inventory.materials||[]){const name=String(item.name||'').trim(),key=name.toLocaleLowerCase(locale());if(name&&!existingNames.has(key))existingNames.set(key,name);}
  for(const name of [...existingNames.values()].sort((a,b)=>a.localeCompare(b,locale()))){const option=document.createElement('option');option.value=name;material.append(option);}
}
function selectCatalogProduct() {
  const value=$('filament-product').value;
  const product=(inventory.catalog||[]).find(item=>[item.material,item.color,item.product,item.sku].filter(Boolean).join(' · ')===value||item.key===value||item.product===value);
  if(!product)return;
  $('filament-brand').value=product.brand||'';$('filament-material').value=product.material||'';$('filament-color').value=product.color||'';$('filament-sku').value=product.sku||'';$('filament-cost').value=Number(product.price_eur||0).toFixed(2);
}

function decodeScannedFilamentId(value) {
  const code=value.trim();
  if(/^R\d{1,39}$/i.test(code)){
    try{
      const hex=BigInt(code.slice(1)).toString(16);
      return hex.length<=32?hex.padStart(32,'0'):null;
    }catch{return null;}
  }
  if(/^[a-f\d]{32}$/i.test(code))return code.toLowerCase();
  return null;
}
function openScannedFilament(event) {
  if(event.key!=='Enter')return;
  if(inventory.filaments_read_only)return;
  const id=decodeScannedFilamentId($('filament-search').value);
  if(!id)return;
  event.preventDefault();
  const item=inventory.filaments.find(spool=>spool.id.toLowerCase()===id);
  if(!item){$('filament-search').value='';setStatus(tr('Aucune bobine ne correspond à ce code-barres.','No spool matches this barcode.'),true);$('filament-search').focus();return;}
  $('filament-brand-filter').value='';$('filament-material-filter').value='';$('filament-location-filter').value='';
  $('filament-search').value=item.id;filamentPage=1;renderFilaments();resetFilamentSearchAfterScan=true;
  setStatus(tr('Bobine trouvée; ses détails sont ouverts.','Spool found; its details are open.'));
  openStockEditor('filament',item);
}
function filamentMatches(item) {
  const query=$('filament-search').value.trim().toLocaleLowerCase(locale());
  return (!query||`${item.id} ${item.brand} ${item.material} ${item.product_key} ${item.color} ${item.sku} ${item.location} ${item.lot_code} ${item.notes}`.toLocaleLowerCase(locale()).includes(query))
    &&(!$('filament-brand-filter').value||item.brand===$('filament-brand-filter').value)
    &&(!$('filament-material-filter').value||item.material===$('filament-material-filter').value)
    &&(!$('filament-location-filter').value||item.location===$('filament-location-filter').value);
}
function renderFilaments() {
  const host=$('filament-list');host.replaceChildren();const filtered=inventory.filaments.filter(filamentMatches);
  const liveIds=new Set(inventory.filaments.map(item=>item.id));
  for(const id of selectedFilaments)if(!liveIds.has(id))selectedFilaments.delete(id);
  $('filament-count').textContent=tr(`${filtered.length} bobine(s) affichée(s) sur ${inventory.filaments.length}.`,`${filtered.length} of ${inventory.filaments.length} spool(s) shown.`);
  filamentPage=renderStockPager('filament-pager',filtered.length,filamentPage,page=>{filamentPage=page;renderFilaments();});
  const pageItems=filtered.slice((filamentPage-1)*stockPageSize,filamentPage*stockPageSize);
  if(!filtered.length){emptyRow(host,6,tr('Aucune bobine ne correspond aux filtres.','No spools match these filters.'));renderFilamentSelection(pageItems);return;}
  for(const item of pageItems){
    const row=document.createElement('tr');
    const spoolLabel=[item.brand,item.material,...(inventory.filaments_read_only?[item.product_key]:[]),item.color,item.sku].filter(Boolean).join(' · ');
    const nameCell=document.createElement('td');
    if(inventory.filaments_read_only){nameCell.textContent=spoolLabel;}
    else{const nameWrap=document.createElement('span');nameWrap.className='stock-spool-label';const checkbox=document.createElement('input');checkbox.type='checkbox';checkbox.className='stock-spool-select';checkbox.checked=selectedFilaments.has(item.id);checkbox.dataset.spoolId=item.id;checkbox.disabled=filamentPrintQueueRunning;checkbox.setAttribute('aria-label',tr(`Sélectionner la bobine ${spoolLabel}`,`Select spool ${spoolLabel}`));checkbox.onchange=()=>{if(checkbox.checked)selectedFilaments.add(item.id);else selectedFilaments.delete(item.id);renderFilaments();};nameWrap.append(checkbox,document.createTextNode(spoolLabel));nameCell.append(nameWrap);}
    row.append(nameCell);
    cellText(row,`${Number(item.remaining_weight_g).toLocaleString(locale())} / ${Number(item.initial_weight_g).toLocaleString(locale())} g`);const costCell=cellText(row,item.purchase_cost_eur==null?'—':money(item.purchase_cost_eur));if(item.purchase_cost_source)costCell.title=item.purchase_cost_source;
    cellText(row,item.location||'—');cellText(row,item.lot_code||item.id.slice(0,8));
    const actions=document.createElement('td');actions.className='stock-actions';
    if(inventory.filaments_read_only){actions.textContent='—';row.append(actions);host.append(row);continue;}
    const edit=makeButton(tr('Détails','Details'));edit.onclick=()=>openStockEditor('filament',item);
    const consume=makeButton(tr('Sortie','Consume'));consume.onclick=async()=>{const amount=promptStockNumber(tr('Poids consommé en grammes :','Consumed weight in grams:'),'0');if(amount===null||amount===undefined)return;try{await api(`/api/stock/filament/${item.id}/movement`,'POST',{type:'consume',quantity:amount,details:tr('Sortie manuelle','Manual use')});setStatus(tr('Stock déduit.','Stock consumed.'));await loadStock();}catch(error){setStatus(error.message,true);}};
    const outputButtons=[];
    if(inventory.label_printer?.qr_enabled){
      const printQr=makeButton(tr('Imprimer QR','Print QR'),'history-link stock-print-direct');
      printQr.onclick=async()=>{if(filamentPrintQueueRunning||filamentDirectPrintRunning)return;filamentDirectPrintRunning=true;printQr.disabled=true;renderFilamentSelection(pageItems);try{await api(`/api/stock/filaments/${item.id}/print-label`,'POST',{format:'qr'});setStatus(tr('Instructions envoyées. L’imprimante ne fournit pas de confirmation d’impression.','Print instructions sent. The printer does not report when physical printing is complete.'));}catch(error){setStatus(error.message,true);}finally{filamentDirectPrintRunning=false;renderFilamentSelection(inventory.filaments.filter(filamentMatches).slice((filamentPage-1)*stockPageSize,filamentPage*stockPageSize));}};
      outputButtons.push(printQr);
    }else{
      const qr=document.createElement('a');qr.href=`/api/stock/filaments/${item.id}/label.pdf?format=qr`;qr.textContent='QR 24 mm';qr.className='history-link';qr.target='_blank';outputButtons.push(qr);
    }
    if(inventory.label_printer?.description_enabled){
      const printDescription=makeButton(tr('Imprimer descriptif','Print details'),'history-link stock-print-direct');
      printDescription.onclick=async()=>{if(filamentPrintQueueRunning||filamentDirectPrintRunning)return;filamentDirectPrintRunning=true;printDescription.disabled=true;renderFilamentSelection(pageItems);try{await api(`/api/stock/filaments/${item.id}/print-label`,'POST',{format:'description'});setStatus(tr('Instructions envoyées. L’imprimante ne fournit pas de confirmation d’impression.','Print instructions sent. The printer does not report when physical printing is complete.'));}catch(error){setStatus(error.message,true);}finally{filamentDirectPrintRunning=false;renderFilamentSelection(inventory.filaments.filter(filamentMatches).slice((filamentPage-1)*stockPageSize,filamentPage*stockPageSize));}};
      outputButtons.push(printDescription);
    }else{
      const label=document.createElement('a');label.href=`/api/stock/filaments/${item.id}/label.pdf?format=description`;label.textContent='54 × 17 mm';label.className='history-link';label.target='_blank';outputButtons.push(label);
    }
    const del=makeButton(tr('Supprimer','Delete'),'history-link history-delete stock-print-delete');del.disabled=filamentPrintQueueRunning;del.onclick=async()=>{if(!confirm(tr('Supprimer cette bobine ?','Delete this spool?')))return;try{await api(`/api/stock/filaments/${item.id}`,'DELETE');await loadStock();}catch(error){setStatus(error.message,true);}};
    actions.append(edit,consume,...outputButtons,del);row.append(actions);host.append(row);
  }
  renderFilamentSelection(pageItems);
}
async function deleteSelectedFilaments(){
  const ids=[...selectedFilaments];if(!ids.length)return;
  const question=tr(`Supprimer ${ids.length} bobine(s) sélectionnée(s) ? Les bobines avec un historique seront archivées afin de conserver leurs mouvements.`,`Delete ${ids.length} selected spool(s)? Spools with history will be archived to preserve their movements.`);
  if(!confirm(question))return;
  const button=$('filament-delete-selected');button.disabled=true;
  try{
    const result=await api('/api/stock/filaments/bulk-delete','POST',{ids});
    selectedFilaments.clear();
    setStatus(tr(`${result.deleted} bobine(s) traitée(s) : ${result.archived} archivée(s), ${result.removed} supprimée(s).`,`${result.deleted} spool(s) processed: ${result.archived} archived, ${result.removed} deleted.`));
    await loadStock();
  }catch(error){setStatus(error.message,true);}
  finally{button.disabled=selectedFilaments.size===0;}
}

function showFilamentPrintQueue(format,total){
  const panel=$('filament-print-queue');panel.hidden=false;panel.classList.remove('hidden');
  $('filament-print-queue-title').textContent=format==='qr'?tr('File d’impression · QR','Print queue · QR'):tr('File d’impression · descriptifs','Print queue · descriptions');
  const progress=$('filament-print-queue-progress');progress.max=Math.max(1,total);progress.value=0;
  progress.setAttribute('aria-valuetext',tr(`0 sur ${total} instruction(s) transmises`,`0 of ${total} print instruction(s) sent`));
  $('filament-print-queue-count').textContent=`0 / ${total}`;
  $('filament-print-queue-status').textContent=tr('Préparation de la file dans le worker…','Preparing the worker queue…');
  $('filament-print-queue-dismiss').hidden=true;
}

function updateFilamentPrintProgress(ids,total,accepted){
  const sent=Math.min(total,Math.max(0,Number(accepted)||0));
  const progress=$('filament-print-queue-progress');progress.max=Math.max(1,total);progress.value=sent;
  progress.setAttribute('aria-valuetext',tr(`${sent} sur ${total} instruction(s) transmises`,`${sent} of ${total} print instruction(s) sent`));
  $('filament-print-queue-count').textContent=`${sent} / ${total}`;
  for(const id of ids.slice(0,sent))selectedFilaments.delete(id);
  for(const checkbox of document.querySelectorAll('.stock-spool-select'))checkbox.checked=selectedFilaments.has(checkbox.dataset.spoolId);
  const pageItems=inventory.filaments.filter(filamentMatches).slice((filamentPage-1)*stockPageSize,filamentPage*stockPageSize);
  renderFilamentSelection(pageItems);
  return sent;
}

function finalFormatLabel(format){return format==='qr'?tr('QR','QR'):tr('descriptif','description');}

function filamentPrintQueueStorageKey(){
  const username=String(window.radisAuth?.user?.username||'').trim().toLowerCase();
  return username?`radis.stock.print-queue.v1:${username}`:null;
}

function savePendingFilamentPrintQueue(queue){
  const key=filamentPrintQueueStorageKey();if(!key)return false;
  try{localStorage.setItem(key,JSON.stringify(queue));return true;}catch{return false;}
}

function readPendingFilamentPrintQueue(){
  const key=filamentPrintQueueStorageKey();if(!key)return null;
  try{
    const queue=JSON.parse(localStorage.getItem(key)||'null');
    if(!queue||!/^[a-f0-9]{32}$/.test(queue.request_id)||!Array.isArray(queue.ids)||!queue.ids.length||queue.ids.length>MAX_FILAMENT_PRINT_QUEUE||!queue.ids.every(id=>typeof id==='string'&&/^[a-f0-9]{32}$/.test(id))||!['qr','description'].includes(queue.format)||queue.job_id&&!/^[a-f0-9]{32}$/.test(queue.job_id))return null;
    return queue;
  }catch{return null;}
}

function clearPendingFilamentPrintQueue(requestId){
  const key=filamentPrintQueueStorageKey();if(!key)return;
  try{const queue=JSON.parse(localStorage.getItem(key)||'null');if(queue?.request_id===requestId)localStorage.removeItem(key);}catch{}
}

function newFilamentPrintRequestId(){
  if(!window.crypto?.randomUUID)throw new Error(tr('Le navigateur ne permet pas de créer une file sécurisée.','This browser cannot create a secure print queue.'));
  return window.crypto.randomUUID().replaceAll('-','').toLowerCase();
}

async function waitForFilamentPrintJob(jobId,ids,format){
  const total=ids.length;let accepted=0;const timeoutAt=Date.now()+3*60*60*1000;
  let terminal=false;
  while(Date.now()<timeoutAt){
    let response,state;
    try{
      response=await fetch(`/api/stock/print-jobs/${encodeURIComponent(jobId)}`,{cache:'no-store'});
      state=await response.json();
      if(!response.ok){
        if(response.status>=500){$('filament-print-queue-status').textContent=tr('Suivi temporairement indisponible; la file continue dans le worker…','Status check temporarily unavailable; the worker queue is still running…');await new Promise(resolve=>setTimeout(resolve,2500));continue;}
        throw new Error(state.detail||tr('Impossible de suivre la file d’impression.','Could not follow the print queue.'));
      }
    }catch(error){
      if(error instanceof TypeError){$('filament-print-queue-status').textContent=tr('Connexion au worker interrompue; nouvelle vérification…','Connection to the worker was interrupted; checking again…');await new Promise(resolve=>setTimeout(resolve,2500));continue;}
      throw error;
    }
    const progress=state.progress||{},result=state.result||{};
    accepted=updateFilamentPrintProgress(ids,total,Math.max(accepted,Number(result.accepted??progress.completed??0)));
    if(['failed','stopped','canceled'].includes(state.status)){
      const detail=state.error||tr('La tâche du worker a échoué. Vérifiez l’imprimante avant de relancer.','The worker task failed. Check the printer before trying again.');
      $('filament-print-queue-status').textContent=tr(`${accepted}/${total} étiquette(s) transmise(s). ${localizedStockError(detail)} Les étiquettes restantes sont toujours sélectionnées.`,`${accepted}/${total} label(s) sent. ${localizedStockError(detail)} Remaining labels are still selected.`).trim();
      terminal=true;
      break;
    }
    if(state.status==='finished'){
      const finalAccepted=updateFilamentPrintProgress(ids,total,Math.max(accepted,Number(result.accepted)||0));
      if(result.status==='finished'){
        $('filament-print-queue-status').textContent=tr(`${finalAccepted} étiquette(s) transmise(s) au service d’impression.`,` ${finalAccepted} label(s) handed to the print service.`).trim();
      }else{
        const detail=result.error?localizedStockError(result.error):tr('La file s’est arrêtée avant la fin.','The queue stopped before completing.');
        const uncertain=result.uncertain?tr('La dernière étiquette a un état incertain; vérifiez l’imprimante avant de la renvoyer.','The last label has an uncertain status; check the printer before resending it.'):'';
        $('filament-print-queue-status').textContent=tr(`${finalAccepted}/${total} étiquette(s) transmise(s). ${detail} ${uncertain} Les étiquettes restantes sont toujours sélectionnées.`,`${finalAccepted}/${total} label(s) sent. ${detail} ${uncertain} Remaining labels are still selected.`).trim();
      }
      terminal=true;
      break;
    }
    const waiting=['queued','deferred','scheduled'].includes(state.status);
    $('filament-print-queue-status').textContent=waiting
      ?tr('En attente dans la file du worker…','Waiting in the worker queue…')
      :tr(`Impression en cours · ${finalFormatLabel(format)} · ${accepted}/${total} transmise(s)…`,`Printing · ${finalFormatLabel(format)} · ${accepted}/${total} sent…`);
    await new Promise(resolve=>setTimeout(resolve,waiting?4000:1500));
  }
  if(Date.now()>=timeoutAt)$('filament-print-queue-status').textContent=tr('Le suivi dépasse le délai d’attente; la tâche reste visible dans Paramètres → Système → Tâches en arrière-plan.','Status polling timed out; the task remains visible in Settings → System → Background tasks.');
  $('filament-print-queue-dismiss').hidden=false;
  return terminal;
}

async function followPendingFilamentPrintQueue(queue){
  filamentPrintQueueRunning=true;showFilamentPrintQueue(queue.format,queue.ids.length);renderFilaments();
  try{
    if(!queue.job_id){
      $('filament-print-queue-status').textContent=tr('Envoi ou reprise de la même file dans le worker…','Submitting or resuming the same worker queue…');
      const queued=await api('/api/stock/filaments/print-queue','POST',{ids:queue.ids,format:queue.format,request_id:queue.request_id});
      queue.job_id=queued.job_id;savePendingFilamentPrintQueue(queue);
    }
    if(await waitForFilamentPrintJob(queue.job_id,queue.ids,queue.format))clearPendingFilamentPrintQueue(queue.request_id);
  }catch(error){
    $('filament-print-queue-status').textContent=localizedStockError(error.message);$('filament-print-queue-dismiss').hidden=false;
    setStatus(localizedStockError(error.message),true);
    if([404,422].includes(error.status))clearPendingFilamentPrintQueue(queue.request_id);
  }finally{
    filamentPrintQueueRunning=false;renderFilaments();
  }
}

async function resumePendingFilamentPrintQueue(){
  const queue=readPendingFilamentPrintQueue();if(!queue||filamentPrintQueueRunning)return;
  $('filament-print-queue-status').textContent=tr('Reprise du suivi de la file d’impression…','Resuming print queue tracking…');
  await followPendingFilamentPrintQueue(queue);
}

async function printSelectedFilaments(format){
  if(filamentPrintQueueRunning)return;
  const pending=readPendingFilamentPrintQueue();
  if(pending){await followPendingFilamentPrintQueue(pending);return;}
  const ids=inventory.filaments.filter(item=>selectedFilaments.has(item.id)).map(item=>item.id);
  if(!ids.length)return;
  if(ids.length>MAX_FILAMENT_PRINT_QUEUE){setStatus(tr(`La file accepte au maximum ${MAX_FILAMENT_PRINT_QUEUE} bobines à la fois.`,`The queue accepts up to ${MAX_FILAMENT_PRINT_QUEUE} spools at a time.`),true);return;}
  let requestId;
  try{requestId=newFilamentPrintRequestId();}catch(error){setStatus(error.message,true);return;}
  const queue={request_id:requestId,ids,format,job_id:null};
  if(!savePendingFilamentPrintQueue(queue)){setStatus(tr('Stockage local indisponible; la reprise après rechargement ne peut pas être garantie.','Local storage is unavailable; recovery after reload cannot be guaranteed.'),true);return;}
  await followPendingFilamentPrintQueue(queue);
}

async function saveStockEditor(event){
  event.preventDefault();if(!editingStock)return;
  const {type,item}=editingStock,payload={};
  $('stock-edit-fields').querySelectorAll('[data-stock-field]').forEach(control=>{payload[control.dataset.stockField]=control.type==='checkbox'?control.checked:control.type==='number'?Number(control.value):control.value;});
  const button=$('stock-edit-save');button.disabled=true;$('stock-edit-error').textContent='';
  try{
    const result=await api(`/api/stock/${type==='filament'?'filaments':'materials'}/${item.id}`,'PUT',payload);
    $('stock-edit-dialog').close();editingStock=null;
    const generated=type==='filament'&&result.lot_code&&result.lot_code!==item.lot_code;
    setStatus(generated?tr(`Bobine enregistrée. Lot / ID : ${result.lot_code}`,`Spool saved. Lot / ID: ${result.lot_code}`):type==='filament'?tr('Bobine mise à jour.','Spool updated.'):tr('Matériel mis à jour.','Item updated.'));
    await loadStock();
  }catch(error){
    const message=localizedStockError(error.message);
    $('stock-edit-error').textContent=message;setStatus(message,true);
  }finally{button.disabled=false;}
}

function categorySelect(value) {
  const select=document.createElement('select');select.add(new Option(tr('Sans catégorie','Uncategorized'),''));
  for(const category of inventory.categories)select.add(new Option(category.name,category.name));
  select.value=value||'';return select;
}
function renderCategories() {
  const host=$('category-list');host.replaceChildren();
  if(!inventory.categories.length){const empty=document.createElement('p');empty.className='stock-filter-count';empty.textContent=tr('Aucune catégorie.','No categories.');host.append(empty);return;}
  for(const category of inventory.categories){const row=document.createElement('div');row.className='stock-category-row';const name=input(category.name);row.append(name);const save=makeButton(tr('Renommer','Rename'),'button button-light');save.onclick=async()=>{try{await api(`/api/stock/categories/${category.id}`,'PUT',{name:name.value});setStatus(tr('Catégorie mise à jour.','Category updated.'));await loadStock();}catch(error){setStatus(error.message,true);}};const remove=makeButton(tr('Supprimer','Delete'),'history-link history-delete');remove.onclick=async()=>{if(!confirm(tr(`Supprimer « ${category.name} » ? Les matériels resteront sans catégorie.`,`Delete “${category.name}”? Items will remain uncategorized.`)))return;try{await api(`/api/stock/categories/${category.id}`,'DELETE');setStatus(tr('Catégorie supprimée.','Category deleted.'));await loadStock();}catch(error){setStatus(error.message,true);}};row.append(save,remove);host.append(row);}
}
function renderMaterials() {
  const host=$('material-list');host.replaceChildren();
  const query=$('material-search').value.trim().toLocaleLowerCase(locale()),category=$('material-category-filter').value,location=$('material-location-filter').value;
  const filtered=inventory.materials.filter(item=>(!query||`${item.id} ${item.name} ${item.category||''} ${item.location} ${item.sku} ${item.notes}`.toLocaleLowerCase(locale()).includes(query))&&(!category||(category==='__none__'?!item.category:item.category===category))&&(!location||item.location===location));
  $('material-count').textContent=tr(`${filtered.length} matériel(s) affiché(s) sur ${inventory.materials.length}.`,`${filtered.length} of ${inventory.materials.length} item(s) shown.`);
  materialPage=renderStockPager('material-pager',filtered.length,materialPage,page=>{materialPage=page;renderMaterials();});
  if(!filtered.length){emptyRow(host,8,tr('Aucun matériel ne correspond aux filtres.','No items match these filters.'));return;}
  for(const item of filtered.slice((materialPage-1)*stockPageSize,materialPage*stockPageSize)){
    const row=document.createElement('tr');cellText(row,item.name);cellText(row,item.sku||'—');
    cellText(row,item.category||tr('Sans catégorie','Uncategorized'));
    const qty=document.createElement('td');qty.textContent=`${Number(item.quantity).toLocaleString(locale())} ${item.unit}`;if(item.quantity<=item.minimum_quantity)qty.classList.add('stock-low');row.append(qty);
    cellText(row,`${Number(item.minimum_quantity).toLocaleString(locale())} ${item.unit}`);
    cellText(row,money(item.unit_cost_eur));cellText(row,item.location||'—');
    const actions=document.createElement('td');actions.className='stock-actions';
    const buy=makeButton(tr('Achat','Purchase'));buy.onclick=()=>changeMaterial(item,'purchase');const consume=makeButton(tr('Sortie','Consume'));consume.onclick=()=>changeMaterial(item,'consume');const adjust=makeButton(tr('Correction','Adjust'));adjust.onclick=()=>changeMaterial(item,'adjustment');
    const edit=makeButton(tr('Détails','Details'));edit.onclick=()=>openStockEditor('material',item);
    const del=makeButton(tr('Supprimer','Delete'),'history-link history-delete');del.onclick=async()=>{if(!confirm(tr('Supprimer ce matériel ?','Delete this item?')))return;try{await api(`/api/stock/materials/${item.id}`,'DELETE');await loadStock();}catch(error){setStatus(error.message,true);}};
    actions.append(buy,consume,adjust,edit,del);row.append(actions);host.append(row);
  }
}
async function changeMaterial(item,type) {
  if(type==='adjustment'){
    const delta=promptStockNumber(tr(`Ajustement signé en ${item.unit} (ex. -1) :`,`Signed adjustment in ${item.unit} (e.g. -1):`),'','nonzero');if(delta===null||delta===undefined)return;
    try{await api(`/api/stock/material/${item.id}/movement`,'POST',{type,adjustment:delta,details:tr('Correction inventaire','Inventory adjustment')});setStatus(tr('Mouvement enregistré.','Movement saved.'));await loadStock();}catch(error){setStatus(error.message,true);}return;
  }
  const amount=promptStockNumber(`${type==='purchase'?tr('Quantité achetée','Quantity purchased'):tr('Quantité consommée','Quantity consumed')} (${item.unit}) :`,type==='purchase'?'1':'0');if(amount===null||amount===undefined)return;
  let totalCost=0;if(type==='purchase'){totalCost=promptStockNumber(tr('Coût total de cet achat (€) :','Total purchase cost (€):'),String(amount*item.unit_cost_eur),'nonnegative');if(totalCost===null||totalCost===undefined)return;}
  try{await api(`/api/stock/material/${item.id}/movement`,'POST',{type,quantity:amount,total_cost_eur:totalCost,details:type==='purchase'?tr('Achat de matériel','Material purchase'):tr('Sortie manuelle','Manual use')});setStatus(tr('Mouvement enregistré.','Movement saved.'));await loadStock();}catch(error){setStatus(error.message,true);}
}
function renderMovements() {
  const host=$('movement-list');host.replaceChildren();const query=$('history-search').value.trim().toLocaleLowerCase(locale()),itemType=$('history-item-filter').value,movementType=$('history-movement-filter').value;
  const filtered=inventory.movements.filter(movement=>{const item=[...inventory.filaments,...inventory.materials].find(entry=>entry.id===movement.item_id);const name=movement.item_label||(item?(item.material||item.name):movement.item_id.slice(0,8));const haystack=`${name} ${movement.reference} ${movement.details} ${movement.actor} ${movement.type} ${movement.item_type}`.toLocaleLowerCase(locale());return(!query||haystack.includes(query))&&(!itemType||itemType===movement.item_type)&&(!movementType||movementType===movement.type);});
  $('history-count').textContent=tr(`${filtered.length} mouvement(s) affiché(s) sur ${inventory.movements.length}.`,`${filtered.length} of ${inventory.movements.length} movement(s) shown.`);
  historyPage=renderStockPager('history-pager',filtered.length,historyPage,page=>{historyPage=page;renderMovements();});
  if(!filtered.length){emptyRow(host,7,tr('Aucun mouvement ne correspond aux filtres.','No movements match these filters.'));return;}
  for(const movement of filtered.slice((historyPage-1)*stockPageSize,historyPage*stockPageSize)){const item=[...inventory.filaments,...inventory.materials].find(entry=>entry.id===movement.item_id);const name=movement.item_label||(item?(item.material||item.name):movement.item_id.slice(0,8));const label=({purchase:tr('Achat','Purchase'),consume:tr('Consommation','Consumption'),adjustment:tr('Ajustement','Adjustment')})[movement.type]||movement.type;const stamp=window.radisFormatDate?window.radisFormatDate(movement.occurred_at,{dateStyle:'short',timeStyle:'short'}):new Date(movement.occurred_at).toLocaleString(locale());const values=[stamp,name,`${movement.item_type==='filament'?tr('Filament','Filament'):tr('Matériel','Item')} · ${label}`,`${movement.quantity>0?'+':''}${movement.quantity} ${movement.unit}`,money(movement.total_cost_eur),movement.reference||movement.details,movement.actor];const row=document.createElement('tr');for(const value of values)cellText(row,value);host.append(row);}
}

async function loadDocuments() {
  if(inventory.filaments_read_only){$('stock-document-select').replaceChildren(new Option(tr('Non disponible avec le stock externe','Unavailable with external stock'),''));$('consume-document').disabled=true;return;}
  const select=$('stock-document-select');try{const docs=await api('/api/stock/documents');select.replaceChildren(new Option(tr('Sélectionner…','Select…'),''));for(const doc of docs){const option=new Option(`${doc.type==='invoice'?tr('Facture','Invoice'):tr('Devis','Quote')} ${doc.reference}${doc.consumed?` · ${tr('déjà déduit','already consumed')}`:''}`,JSON.stringify({type:doc.type,id:doc.id}));option.disabled=doc.consumed;select.add(option);}$('consume-document').disabled=!docs.some(doc=>!doc.consumed);}catch{$('consume-document').disabled=true;}
}
async function loadStock() {
  try{inventory=await api('/api/stock?history_limit=5000');translateStock();configureStockSourceView();renderFilamentStockSummary();const filamentId=new URLSearchParams(location.search).get('filament');if(filamentId&&!$('filament-search').value&&!inventory.filaments_read_only)$('filament-search').value=filamentId;catalogDatalist();refreshFilters();renderCategories();renderFilaments();renderMaterials();renderMovements();await loadDocuments();if(inventory.language==='en'){$('stock-heading').textContent='Stock';$('stock-subtitle').textContent='Spools, consumables, locations and inventory movements.';}}
  catch(error){setStatus(error.message,true);}
}

async function postImport(commit) {
  if(!pendingImportFile)return;
  const body=new FormData();body.append('file',pendingImportFile);body.append('default_weight_g',$('import-default-weight').value||'1000');body.append('price_currency',$('import-price-currency').value||'EUR');body.append('commit',String(commit));
  const response=await fetch('/api/stock/filaments/import',{method:'POST',body});const result=await response.json();if(!response.ok)throw new Error(localizedStockError(result.detail||'Import failed.'));return result;
}
function showImportPreview(result) {
  const host=$('import-preview');host.replaceChildren();host.classList.remove('hidden');
  const title=document.createElement('b');title.textContent=tr(`${result.spool_count} bobine(s) détectée(s) · source ${result.source}.`,`${result.spool_count} spool(s) found · source ${result.source}.`);host.append(title);
  const skipped=document.createElement('p');skipped.textContent=tr(`${result.skipped_unavailable} ligne(s) hors stock ignorée(s).`,`${result.skipped_unavailable} out-of-stock row(s) skipped.`);host.append(skipped);
  if(result.duplicates){const duplicateNote=document.createElement('p');duplicateNote.textContent=tr(`${result.duplicates} bobine(s) déjà présente(s) seront ignorée(s), sans nouveau mouvement de stock.`,`${result.duplicates} existing spool(s) will be skipped without adding stock movements.`);host.append(duplicateNote);}
  const conflicts=result.conflicts||[];
  if(conflicts.length){const conflictNote=document.createElement('p');conflictNote.className='stock-import-conflict';conflictNote.setAttribute('role','alert');conflictNote.textContent=tr(`${conflicts.length} conflit(s) détecté(s) : l’import est bloqué. Corrigez ou retirez les lignes signalées avant de confirmer.`,` ${conflicts.length} conflict(s) found: import is blocked. Correct or remove the listed rows before confirming.`).trim();host.append(conflictNote);const list=document.createElement('ul');for(const conflict of conflicts){const entry=document.createElement('li');entry.textContent=tr(`Ligne ${conflict.line} · ID ${conflict.external_id}: ${conflict.fields.join(', ')}`,`Row ${conflict.line} · ID ${conflict.external_id}: ${conflict.fields.join(', ')}`);list.append(entry);}host.append(list);}
  for(const warning of result.warnings||[]){const note=document.createElement('p');note.textContent=`⚠ ${translateImportWarning(warning)}`;host.append(note);}
  if(result.sample?.length){const table=document.createElement('table'),body=document.createElement('tbody');table.className='stock-table';for(const item of result.sample){const row=document.createElement('tr');for(const value of [`${item.brand} · ${item.material} · ${item.color}`,`${item.initial_weight_g} g`,money(item.purchase_cost_eur),item.location,item.external_id])cellText(row,value);body.append(row);}table.append(body);host.append(table);}
  $('commit-import').hidden=false;$('commit-import').disabled=conflicts.length>0;
}
async function waitForStockJob(kind,jobId) {
  const endpoint=kind==='import'?'import-jobs':'export-jobs',en=inventory.language==='en';
  for(let attempt=0;attempt<1200;attempt++){
    const response=await fetch(`/api/stock/${endpoint}/${encodeURIComponent(jobId)}`,{cache:'no-store'}),state=await response.json();
    if(!response.ok)throw new Error(state.detail||tr('Impossible de suivre la tâche de stock.','Could not follow the stock task.'));
    if(state.status==='finished')return state.result||{};
    if(['failed','stopped','canceled'].includes(state.status)){const error=new Error(state.error||tr('La tâche de stock a échoué. Consultez les journaux du worker.','The stock task failed. Check the worker logs.'));error.jobId=jobId;error.taskKind=kind;throw error;}
    const progress=state.progress;const progressText=progress?` · ${progress.percent}% (${progress.completed}/${progress.total})`:'';
    $('stock-job-status').textContent=tr(`Traitement en arrière-plan… (${state.status})${progressText}`,`Processing in background… (${state.status})${progressText}`);
    await new Promise(resolve=>setTimeout(resolve,1500));
  }
  throw new Error(en?'The stock task is still running; check again later.':'La tâche de stock est toujours en cours ; vérifiez son état plus tard.');
}
async function downloadStockExport() {
  const button=$('filament-export');button.disabled=true;$('stock-job-status').textContent=tr('Préparation de l’export…','Preparing export…');
  try{
    let response=await fetch(`/api/stock/filaments/export?format=${encodeURIComponent($('filament-export-format').value)}`),job;
    if(response.status===202){const queued=await response.json();job=await waitForStockJob('export',queued.job_id);response=await fetch(job.download_url,{cache:'no-store'});}
    if(!response.ok){const error=await response.json().catch(()=>({}));throw new Error(error.detail||tr('Échec de l’export.','Export failed.'));}
    const blob=await response.blob(),url=URL.createObjectURL(blob),anchor=document.createElement('a');anchor.href=url;anchor.download=job?.filename||({'radis':'radis-filaments-stock.csv','spoolman':'spoolman-spools.csv','inventree':'inventree-stock-items.csv'}[$('filament-export-format').value]||'filament-stock.csv');document.body.append(anchor);anchor.click();anchor.remove();URL.revokeObjectURL(url);
    $('stock-job-status').textContent=tr('Export téléchargé.','Export downloaded.');
  }catch(error){$('stock-job-status').textContent=error.message;}finally{button.disabled=false;}
}
function translateImportWarning(warning) {
  if(inventory.language!=='en')return warning;
  const translations=[
    [/^Poids absent pour certaines lignes : (.+) utilisé par défaut\.$/,(_,weight)=>`Weight is missing for some rows; using ${weight} by default.`],
    [/^Les prix en ([A-Z]{3}) ont été convertis en EUR avec le dernier taux BCE enregistré\.$/,(_,currency)=>`Prices in ${currency} were converted to EUR using the latest saved ECB rate.`],
    [/^Les prix en ([A-Z]{3}) n’ont pas été convertis faute de taux BCE; leur coût est laissé à 0 € et le montant d’origine est conservé en note\.$/,(_,currency)=>`Prices in ${currency} could not be converted because no ECB rate is saved. Cost is set to €0 and the original amount is kept in the notes.`],
    [/^Certaines quantités ne sont pas des nombres entiers; ces lignes sont importées comme une bobine chacune\.$/,'Some quantities are not whole numbers; each of those rows is imported as one spool.'],
    [/^Certaines lignes n’ont pas d’identifiant source; la détection des doublons dépendra du fichier exact et de son ordre\.$/,'Some rows have no source ID; duplicate detection will rely on the exact file contents and row order.'],
    [/^Les quantités supérieures à 1 ont été décomposées en bobines individuelles; chaque unité garde un identifiant séparé\.$/,'Quantities greater than one were split into individual spools, each with its own import ID.'],
    [/^InvenTree ne donne pas toujours le poids restant; la bobine est importée comme pleine\.$/,'InvenTree does not always provide the remaining weight; the spool is imported as full.']
  ];
  for(const [pattern,replacement] of translations){const match=warning.match(pattern);if(match)return typeof replacement==='function'?replacement(...match):replacement;}
  return warning;
}
function wireForms() {
  for(const id of ['filament-search','filament-brand-filter','filament-material-filter','filament-location-filter'])$(id).addEventListener(id==='filament-search'?'input':'change',()=>{filamentPage=1;renderFilaments();});
  $('filament-search').addEventListener('keydown',openScannedFilament);
  $('filament-select-page').addEventListener('change',event=>{const pageItems=inventory.filaments.filter(filamentMatches).slice((filamentPage-1)*stockPageSize,filamentPage*stockPageSize);for(const item of pageItems){if(event.target.checked)selectedFilaments.add(item.id);else selectedFilaments.delete(item.id);}renderFilaments();});
  $('filament-clear-selection').addEventListener('click',()=>{selectedFilaments.clear();renderFilaments();});
  $('filament-delete-selected').addEventListener('click',deleteSelectedFilaments);
  $('filament-print-selected-qr').addEventListener('click',()=>printSelectedFilaments('qr'));
  $('filament-print-selected-description').addEventListener('click',()=>printSelectedFilaments('description'));
  $('filament-print-queue-dismiss').addEventListener('click',()=>{$('filament-print-queue').hidden=true;$('filament-print-queue').classList.add('hidden');});
  for(const id of ['material-search','material-category-filter','material-location-filter'])$(id).addEventListener(id==='material-search'?'input':'change',()=>{materialPage=1;renderMaterials();});
  for(const id of ['history-search','history-item-filter','history-movement-filter'])$(id).addEventListener(id==='history-search'?'input':'change',()=>{historyPage=1;renderMovements();});
  $('filament-product').addEventListener('change',selectCatalogProduct);
  $('filament-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;try{const result=await api('/api/stock/filaments','POST',{product_key:(inventory.catalog||[]).find(p=>p.material===$('filament-material').value&&p.brand===$('filament-brand').value)?.key||'',brand:$('filament-brand').value,material:$('filament-material').value,color:$('filament-color').value,sku:$('filament-sku').value,initial_weight_g:Number($('filament-weight').value),purchase_cost_eur:Number($('filament-cost').value),location:$('filament-location').value,lot_code:$('filament-lot').value,notes:$('filament-notes').value,low_stock_alert_enabled:$('filament-alert-enabled').checked,low_stock_alert_mode:$('filament-alert-mode').value,low_stock_alert_threshold_g:Number($('filament-alert-threshold').value)});form.reset();$('filament-weight').value='1000';$('filament-alert-threshold').value='0';setStatus(tr(`Bobine ajoutée. Lot / ID : ${result.lot_code}`,`Spool added. Lot / ID: ${result.lot_code}`));await loadStock();}catch(error){setStatus(localizedStockError(error.message),true);}};
  $('material-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;try{await api('/api/stock/materials','POST',{name:$('material-name').value,category:$('material-category').value,quantity:Number($('material-quantity').value),unit:$('material-unit').value,minimum_quantity:Number($('material-minimum').value),unit_cost_eur:Number($('material-unit-cost').value),location:$('material-location').value,sku:$('material-sku').value,notes:$('material-notes').value,low_stock_alert_enabled:$('material-alert-enabled').checked});form.reset();$('material-unit').value='pièce';setStatus(tr('Matériel ajouté.','Item added.'));await loadStock();}catch(error){setStatus(error.message,true);}};
  $('category-form').onsubmit=async event=>{event.preventDefault();const form=event.currentTarget;try{await api('/api/stock/categories','POST',{name:$('category-name').value});form.reset();setStatus(tr('Catégorie ajoutée.','Category added.'));await loadStock();}catch(error){setStatus(error.message,true);}};
  $('filament-import-form').onsubmit=async event=>{event.preventDefault();pendingImportFile=$('filament-import-file').files[0]||null;if(!pendingImportFile){setStatus(tr('Sélectionnez un fichier.','Select a file.'),true);return;}try{const preview=await postImport(false);showImportPreview(preview);setStatus(tr('Analyse terminée. Vérifiez les lignes avant import.','Preview ready. Review the rows before importing.'));}catch(error){$('import-preview').classList.remove('hidden');$('import-preview').textContent=error.message;$('commit-import').hidden=true;setStatus(error.message,true);}};
  $('commit-import').onclick=async()=>{if(!confirm(tr('Importer les bobines affichées ? Les identifiants déjà importés seront ignorés.','Import these spools? Previously imported IDs will be skipped.')))return;const button=$('commit-import');button.disabled=true;try{let result=await postImport(true);if(result.status==='queued'){setStatus(tr('Import placé en arrière-plan…','Import queued in the background…'));result=await waitForStockJob('import',result.job_id);}$('commit-import').hidden=true;$('import-preview').classList.add('hidden');$('stock-job-status').textContent='';setStatus(tr(`${result.imported} bobine(s) importée(s), ${result.duplicates} doublon(s) ignoré(s), ${result.renumbered_lots||0} Lot/ID attribué(s) automatiquement.`,`${result.imported} spool(s) imported; ${result.duplicates} duplicate(s) skipped; ${result.renumbered_lots||0} Lot/ID(s) generated.`));await loadStock();}catch(error){setStatus(error.message,true);if(error.jobId&&error.taskKind==='import'){const retry=document.createElement('button');retry.type='button';retry.className='button button-light';retry.textContent=tr('Relancer l’import','Retry import');retry.onclick=async()=>{retry.disabled=true;try{const response=await fetch(`/api/stock/import-jobs/${encodeURIComponent(error.jobId)}/retry`,{method:'POST'}),queued=await response.json();if(!response.ok)throw new Error(queued.detail||'Relance impossible.');const result=await waitForStockJob('import',queued.job_id);$('stock-job-status').replaceChildren();setStatus(tr(`${result.imported} bobine(s) importée(s), ${result.duplicates} doublon(s) ignoré(s).`,`${result.imported} spool(s) imported; ${result.duplicates} duplicate(s) skipped.`));await loadStock();}catch(retryError){$('stock-job-status').textContent=retryError.message;}finally{retry.remove();}};$('stock-job-status').replaceChildren(document.createTextNode(error.message+' '),retry);}}finally{button.disabled=false;}};
  $('filament-export').addEventListener('click',downloadStockExport);
  $('consume-document').onclick=async()=>{if(!$('stock-document-select').value)return;try{const result=await api('/api/stock/consume-document','POST',JSON.parse($('stock-document-select').value));setStatus(tr(`Consommation enregistrée pour ${result.reference}.`,`Consumption recorded for ${result.reference}.`));await loadStock();}catch(error){setStatus(error.message,true);}};
  $('stock-edit-form').addEventListener('submit',saveStockEditor);
  $('stock-edit-close').onclick=$('stock-edit-cancel').onclick=()=>{$('stock-edit-dialog').close();editingStock=null;};
  $('stock-edit-dialog').addEventListener('close',()=>{if(resetFilamentSearchAfterScan){resetFilamentSearchAfterScan=false;$('filament-search').value='';filamentPage=1;renderFilaments();$('filament-search').focus();}editingStock=null;});
}

document.addEventListener('DOMContentLoaded',async()=>{stockTabs();wireForms();try{await window.radisAuthReady;await loadStock();await resumePendingFilamentPrintQueue();}catch(error){setStatus(error.message,true);}});
