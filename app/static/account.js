const $=id=>document.getElementById(id);
const roleLabels={admin:['Admin','Admin'],quotes:['Devis','Quotes'],billing:['Facturation','Billing'],stock:['GestionStock','Stock management'],budget:['Budget','Budget']};
const claimLabels={
  name:['Nom','Name'],displayname:['Nom affiché','Display name'],cn:['Nom','Name'],username:['Nom d’utilisateur','Username'],preferredusername:['Identifiant','Username'],
  email:['E-mail','Email'],emailverified:['E-mail vérifié','Email verified'],description:['Description','Description'],groups:['Groupes RADIS','RADIS groups'],
  givenname:['Prénom','Given name'],familyname:['Nom de famille','Family name'],middlename:['Deuxième prénom','Middle name'],nickname:['Surnom','Nickname'],
  employeenumber:['Numéro de l’employé','Employee number'],employeeid:['Numéro de l’employé','Employee ID'],department:['Service','Department'],employeetype:['Type d’employé','Employee type'],title:['Fonction','Job title'],
  telephonenumber:['Téléphone professionnel','Work phone'],homephone:['Téléphone domicile','Home phone'],mobile:['Téléphone mobile','Mobile phone'],mobilephone:['Téléphone mobile','Mobile phone'],
  postaladdress:['Adresse','Address'],address:['Adresse','Address'],streetaddress:['Rue','Street address'],locality:['Ville','City'],postalcode:['Code postal','Postal code'],birthday:['Anniversaire','Birthday'],birthdate:['Date de naissance','Birth date'],
  locale:['Langue','Language'],zoneinfo:['Fuseau horaire','Time zone'],website:['Site web','Website'],profile:['Profil','Profile']
};
function displayClaimKey(key,en){
  const normalized=String(key).replace(/[_-]/g,'').toLowerCase();
  if(claimLabels[normalized])return claimLabels[normalized][en?1:0];
  return String(key).replace(/([a-z0-9])([A-Z])/g,'$1 $2').replace(/[_-]+/g,' ').replace(/^./,value=>value.toLocaleUpperCase(en?'en':'fr'));
}
function displayClaimValue(value,en){
  if(value===null||value===undefined)return'';
  if(typeof value==='boolean')return value?(en?'Yes':'Oui'):(en?'No':'Non');
  if(Array.isArray(value))return value.map(item=>displayClaimValue(item,en)).filter(Boolean).join(', ');
  if(typeof value==='object')return Object.entries(value).map(([key,item])=>`${displayClaimKey(key,en)}: ${displayClaimValue(item,en)}`).filter(Boolean).join(' · ');
  return String(value);
}
function renderRoles(roles,en){
  const host=$('account-roles');host.replaceChildren();
  for(const role of roles||[]){const pill=document.createElement('span');pill.className='account-role';pill.textContent=(roleLabels[role]||[role,role])[en?1:0];host.append(pill);}
}
function renderClaims(profile,en){
  const section=$('account-claims-section'),groupSection=$('account-groups-section'),host=$('account-claims'),groups=$('account-groups');
  host.replaceChildren();groups.replaceChildren();
  const entries=Object.entries(profile||{}).filter(([key,value])=>key!=='groups'&&value!==''&&value!==null&&value!==undefined);
  const appGroups=Array.isArray(profile?.groups)?profile.groups:[];
  if(entries.length){
    for(const [key,value] of entries){const term=document.createElement('dt');term.textContent=displayClaimKey(key,en);const detail=document.createElement('dd');detail.textContent=displayClaimValue(value,en);host.append(term,detail);}
    section.classList.remove('hidden');
  }else section.classList.add('hidden');
  if(appGroups.length){
    for(const group of appGroups){const pill=document.createElement('span');pill.className='account-role account-group';pill.textContent=String(group);groups.append(pill);}
    groupSection.classList.remove('hidden');
  }else groupSection.classList.add('hidden');
}
function setEnglish(en){
  if(!en)return;
  document.documentElement.lang='en';
  $('account-eyebrow').textContent='MY ACCOUNT';$('account-security-eyebrow').textContent='SECURITY';
  $('account-name').textContent='Account';$('account-profile-heading').textContent='Identity provider information';$('account-profile-note').textContent='These details are read-only and provided by your identity provider.';$('account-groups-heading').textContent='RADIS groups';
  $('account-heading').textContent='Change password';$('current-password-label').childNodes[0].textContent='Current password';$('new-password-label').childNodes[0].textContent='New password';$('confirm-password-label').childNodes[0].textContent='Confirm new password';$('password-submit').textContent='Save new password';
  const footer=document.querySelector('footer');if(footer){footer.children[0].textContent='Project by RADIS Laboratory';footer.children[1].textContent='Catalogue prices are estimates; verify the final price with the supplier.';}
}
async function initAccount(){
  let en=false;
  try{
    const response=await fetch('/api/auth/status'),status=await response.json();if(!response.ok||!status.authenticated)throw new Error('Session expirée.');
    en=status.language==='en';setEnglish(en);window.applySiteBranding?.(status.branding||{},status.language||'fr');
    const user=status.user||{};
    $('account-name').textContent=user.display_name||user.username||'—';
    $('account-username').textContent=user.username&&user.username!==user.display_name?`${en?'Sign-in identifier':'Identifiant de connexion'} · ${user.username}`:'';
    renderRoles(user.roles,en);
    if(user.provider==='oidc'){
      try{const response=await fetch('/api/auth/profile',{cache:'no-store'});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Claims indisponibles.');renderClaims(result.claims||{},en);}
      catch(error){$('account-status').textContent=window.radisTranslateAuthError?.(error.message,en?'en':'fr')||error.message;}
    }
    if(user.provider==='authentik'||user.provider==='oidc'){
      $('password-form').classList.add('hidden');$('account-note').textContent=en?'Your password is managed by your identity provider.':'Votre mot de passe est géré par votre fournisseur d’identité.';$('account-note').classList.remove('hidden');return;
    }
    if(user.must_change_password){$('current-password-label').classList.add('hidden');$('current-password').required=false;$('account-note').textContent=en?'Replace the initial or temporary password before continuing.':'Le mot de passe initial ou temporaire doit être remplacé avant de continuer.';$('account-note').classList.remove('hidden');}
  }catch(error){$('account-status').textContent=window.radisTranslateAuthError?.(error.message,en?'en':'fr')||error.message;return;}
  $('password-form').addEventListener('submit',async event=>{event.preventDefault();const next=$('new-password').value;if(next!==$('confirm-password').value){$('account-status').textContent=en?'The new passwords do not match.':'Les deux nouveaux mots de passe ne correspondent pas.';return;}if(next.length<12){$('account-status').textContent=en?'Use at least 12 characters.':'Le mot de passe doit contenir au moins 12 caractères.';return;}const button=$('password-submit');button.disabled=true;try{const response=await fetch('/api/auth/password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({current_password:$('current-password').value,new_password:next})});const result=await response.json();if(!response.ok)throw new Error(result.detail||'Modification refusée.');$('account-status').textContent=en?'Password changed. Redirecting to sign in…':'Mot de passe modifié. Redirection vers la connexion…';setTimeout(()=>location.assign('/login'),900);}catch(error){$('account-status').textContent=window.radisTranslateAuthError?.(error.message,en?'en':'fr')||error.message;}finally{button.disabled=false;}});
}
document.addEventListener('DOMContentLoaded',initAccount);
