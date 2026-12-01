const $=id=>document.getElementById(id);
async function initLogin(){
  let status;
  try{const response=await fetch('/api/auth/status',{cache:'no-store'});status=await response.json();if(!response.ok)throw new Error(status.detail||'Service indisponible.');window.applySiteBranding?.(status.branding||{},status.language||'fr');}
  catch(error){$('login-status').textContent=window.radisTranslateAuthError?.(error.message,status?.language||'fr')||error.message;return;}
  const en=status.language==='en';
  if(en){document.documentElement.lang='en';$('login-description').textContent='Sign in to access the application.';$('login-form').querySelector('label:first-child').childNodes[0].textContent='Username';$('login-form').querySelector('label:nth-child(2)').childNodes[0].textContent='Password';$('login-submit').textContent='Sign in';}
  if(status.authenticated){redirect(status.user);return;}
  const provider=status.provider||'local';
  const fallback=provider==='local'||Boolean(status.local_admin_fallback);
  const sso=$('sso-link');
  if(provider==='authentik'||provider==='oidc'){
    sso.href=provider==='oidc'?'/api/auth/oidc/login':`/outpost.goauthentik.io/start/?rd=${encodeURIComponent(location.origin+'/')}`;
    sso.textContent=provider==='oidc'?(en?'Continue with Synology SSO':'Continuer avec Synology SSO'):(en?'Continue with Authentik':'Continuer avec Authentik');sso.classList.remove('hidden');
    $('login-description').textContent=en?'Sign in with your organization. Local Admin recovery is available if enabled.':'Connectez-vous avec votre fournisseur SSO. Le secours Admin local est disponible s’il est activé.';
    if(!fallback){$('login-form').classList.add('hidden');$('login-description').textContent=en?'Sign-in is managed by your organization.':'La connexion est gérée par votre fournisseur SSO.';}
  }
  $('login-form').addEventListener('submit',async event=>{event.preventDefault();const button=$('login-submit');button.disabled=true;$('login-status').textContent=en?'Signing in…':'Connexion…';try{const response=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:$('login-username').value,password:$('login-password').value})});const result=await response.json();if(!response.ok)throw new Error(result.detail||(en?'Sign-in failed.':'Connexion refusée.'));location.assign(result.must_change_password?'/account':destination(result.roles));}catch(error){$('login-status').textContent=window.radisTranslateAuthError?.(error.message,en?'en':'fr')||error.message;}finally{button.disabled=false;}});
}
function destination(roles=[]){return roles.includes('admin')||roles.includes('quotes')?'/':roles.includes('stock')?'/stock':'/invoices';}
function redirect(user){location.replace(user.must_change_password?'/account':destination(user.roles||[]));}
document.addEventListener('DOMContentLoaded',initLogin);
