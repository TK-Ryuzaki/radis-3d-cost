(() => {
  const nativeFetch=window.fetch.bind(window);
  let resolveAuthReady;
  window.radisAuthReady=new Promise(resolve=>{resolveAuthReady=resolve;});
  window.radisTranslateAuthError=(message,language='fr')=>{
    if(language!=='en')return message;
    const translations={
      'Nom d’utilisateur ou mot de passe incorrect.':'Incorrect username or password.',
      'Identifiants invalides.':'Invalid credentials.',
      'Trop de tentatives. Réessayez dans 15 minutes.':'Too many attempts. Try again in 15 minutes.',
      'Le service de connexion est indisponible.':'The authentication service is unavailable.',
      'Le contrôle de sécurité est temporairement indisponible.':'The security check is temporarily unavailable.',
      'L’accès local de secours est désactivé ou refusé pour cette adresse IP.':'Local recovery access is disabled or this IP address is not allowed.',
      'Authentification Authentik requise; seul un administrateur local peut utiliser le secours.':'Authentik sign-in is required; only a local administrator can use recovery access.',
      'Authentification SSO requise; seul un administrateur local peut utiliser le secours.':'SSO sign-in is required; only a local administrator can use recovery access.',
      'Le mot de passe actuel est incorrect.':'The current password is incorrect.',
      'Le nouveau mot de passe doit contenir au moins 12 caractères.':'The new password must have at least 12 characters.',
      'Le mot de passe est géré par Authentik.':'Your password is managed by Authentik.',
      'Lien invité invalide ou expiré.':'Guest link is invalid or expired.',
      'Référence incorrecte ou lien expiré.':'Incorrect reference or expired link.',
      'Référence, code incorrect ou lien expiré.':'Incorrect reference or identification code, or expired link.',
      'Le document n’est plus disponible.':'The document is no longer available.',
      'Le PDF du document n’est plus disponible.':'The document PDF is no longer available.',
      'Saisissez le type, la référence et le code d’identification du document.':'Enter the document type, exact reference and identification code.',
      'Le secret client OIDC n’est pas configuré dans Paramètres.':'The OIDC client secret is not configured in Settings.',
      'Configurez le domaine public HTTPS dans Paramètres > Identité du site.':'Set the public HTTPS domain in Settings > Site identity.',
      'Le mode OIDC n’est pas activé.':'OIDC is not enabled.',
      'La connexion SSO a échoué ou a expiré.':'SSO sign-in failed or expired.',
      'Le fournisseur OIDC n’a pas retourné d’identité vérifiable.':'The OIDC provider did not return a verifiable identity.',
      'Aucun groupe RADIS autorisé n’est attribué à ce compte SSO.':'This SSO account is not assigned to an allowed RADIS group.',
      'En mode SSO, seuls des comptes locaux Admin de secours peuvent être créés, et uniquement si le secours local est activé.':'In SSO mode, only local Admin recovery accounts can be created, and only when local recovery is enabled.',
      'Nom affiché ou groupe invalide.':'Invalid display name or group.',
      'Le mot de passe temporaire doit contenir au moins 12 caractères.':'The temporary password must have at least 12 characters.',
      'Ce nom d’utilisateur existe déjà.':'That username already exists.',
      'Utilisateur introuvable.':'User not found.',
      'En mode SSO, un compte local de secours doit conserver uniquement le groupe Admin.':'In SSO mode, a local recovery account must have only the Admin group.',
      'Vous ne pouvez pas désactiver ou rétrograder votre propre compte.':'You cannot disable or downgrade your own account.',
      'Il doit rester au moins un administrateur actif.':'At least one active administrator must remain.',
      'Utilisez la page Compte pour changer votre propre mot de passe.':'Use the Account page to change your own password.',
      'Vous ne pouvez pas supprimer votre propre compte.':'You cannot delete your own account.',
      'Le mot de passe doit contenir au moins 12 caractères.':'The password must have at least 12 characters.'
    };
    return translations[message]||message;
  };
  const readCookie=name=>document.cookie.split('; ').find(part=>part.startsWith(`${name}=`))?.slice(name.length+1)||'';
  window.fetch=(input,init={})=>{
    const method=String(init.method||(input instanceof Request?input.method:'GET')).toUpperCase();
    if(!['GET','HEAD','OPTIONS'].includes(method)){
      const headers=new Headers(init.headers||(input instanceof Request?input.headers:undefined));
      const csrf=readCookie('radis_csrf');if(csrf)headers.set('X-CSRF-Token',decodeURIComponent(csrf));
      init={...init,headers,credentials:'same-origin'};
    }
    return nativeFetch(input,init);
  };
  window.applySiteBranding=(branding={},language='fr')=>{
    const site=branding.site_title||'RADIS Laboratory';
    const page=branding.page_title||'Calculateur impression 3D';
    document.title=site;
    const favicon=document.getElementById('site-favicon')||document.querySelector('link[rel~="icon"]');
    if(favicon)favicon.href=`${branding.favicon_url||'/static/favicon.svg'}?v=${encodeURIComponent(branding.favicon_url||'default')}`;
    const logo=document.getElementById('site-logo')||document.querySelector('.auth-logo');
    if(logo){logo.src=`${branding.logo_url||'/static/logo.svg'}?v=${encodeURIComponent(branding.logo_url||'default')}`;logo.classList.remove('hidden');}
    const brand=document.getElementById('site-brand-title');if(brand)brand.textContent=site;
    const heading=document.getElementById('site-heading');if(heading)heading.textContent=language==='en'&&page==='Calculateur impression 3D'?'3D Printing Cost Calculator':page;
    const mark=document.getElementById('brand-mark');if(mark)mark.classList.toggle('hidden',Boolean(branding.logo_url));
  };
  window.applySiteAppearance=(appearance={})=>{
    const root=document.documentElement;
    const numeric={
      ui_font_body_px:['--ui-font-body',12,20,16],ui_font_small_px:['--ui-font-small',9,16,11],
      ui_font_table_px:['--ui-font-table',9,16,10],ui_font_title_px:['--ui-font-title',22,34,26],
      ui_content_width_px:['--ui-content-width',1000,1800,1460]
    };
    for(const [key,[property,min,max,fallback]] of Object.entries(numeric)){
      const value=Number(appearance[key]);root.style.setProperty(property,`${Number.isFinite(value)?Math.min(max,Math.max(min,value)):fallback}px`);
    }
    const density=appearance.ui_density||'standard';
    const spacing={compact:{card:'15px',section:'11px',cell:'3px',main:'24px'},standard:{card:'20px',section:'15px',cell:'5px',main:'32px'},comfortable:{card:'24px',section:'20px',cell:'8px',main:'38px'}}[density]||{card:'20px',section:'15px',cell:'5px',main:'32px'};
    root.style.setProperty('--ui-card-padding',spacing.card);root.style.setProperty('--ui-section-gap',spacing.section);
    root.style.setProperty('--ui-table-cell-y',spacing.cell);root.style.setProperty('--ui-main-padding',spacing.main);
  };
  function renderAppVersion(versionData,language='fr'){
    document.querySelectorAll('[data-app-version]').forEach(host=>{
      const version=versionData.version||'—',check=versionData.update_check||{};
      host.replaceChildren();host.title='';
      const label=document.createElement('span');label.textContent=`Version v${version}`;host.append(label);
      const separator=()=>host.append(document.createTextNode(' · '));
      const addLink=(href,text)=>{
        if(!href)return;
        const link=document.createElement('a');link.href=href;link.target='_blank';link.rel='noopener noreferrer';link.textContent=text;host.append(link);
      };
      if(versionData.installed_release_url){separator();addLink(versionData.installed_release_url,language==='en'?'Release notes':'Notes de version');}
      if(check.status==='update_available'&&check.release_url){
        separator();addLink(check.release_url,language==='en'?`New version v${check.latest_version} available`:`Nouvelle version v${check.latest_version} disponible`);host.classList.add('app-version-update');
      }else if(check.status==='current'){
        separator();host.append(document.createTextNode(language==='en'?'Up to date':'À jour'));host.classList.remove('app-version-update');
      }else if(check.status==='unavailable'){
        separator();host.append(document.createTextNode(language==='en'?'Update check unavailable':'Vérification indisponible'));
        host.title=language==='en'?'GitHub release check unavailable.':'Vérification des versions GitHub indisponible.';host.classList.remove('app-version-update');
      }else host.classList.remove('app-version-update');
      if(versionData.license_url){separator();addLink(versionData.license_url,language==='en'?'PolyForm Noncommercial License 1.0.0':'Licence PolyForm Noncommercial 1.0.0');}
    });
  }
  function loadAppVersion(language){
    nativeFetch('/api/version',{cache:'no-store'}).then(async response=>{
      if(!response.ok)return;
      const result=await response.json();renderAppVersion(result,language);
    }).catch(()=>{});
  }
  document.addEventListener('DOMContentLoaded',async()=>{
    try{
      const response=await nativeFetch('/api/auth/status',{cache:'no-store'});const status=await response.json();
      if(!response.ok)throw new Error(status.detail||'Authentication unavailable.');
      window.applySiteBranding(status.branding||{},status.language||'fr');
      window.applySiteAppearance(status.appearance||{});
      const timeZone=status.time_zone||'Europe/Brussels',language=status.language==='en'?'en-GB':'fr-BE';
      const serverTimestamp=Date.parse(status.server_time||'');
      const serverOffset=Number.isFinite(serverTimestamp)?serverTimestamp-Date.now():0;
      window.radisTimeZone=timeZone;
      window.radisNow=()=>new Date(Date.now()+serverOffset);
      window.radisFormatDate=(value,options={})=>{
        if(!value)return '';
        const dateOnly=typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value);
        const date=dateOnly?new Date(`${value}T12:00:00Z`):new Date(value);
        return new Intl.DateTimeFormat(language,{...options,timeZone:dateOnly?'UTC':timeZone}).format(date);
      };
      renderAppVersion(status,status.language||'fr');loadAppVersion(status.language||'fr');
      const nav=document.getElementById('app-navigation');
      if(!status.authenticated){resolveAuthReady(null);if(document.body.dataset.page!=='login'&&document.body.dataset.page!=='guest')location.replace('/login');return;}
      window.radisAuth=status;resolveAuthReady(status);
      const english=status.language==='en';
      if(status.user.roles.includes('admin')){
        const main=document.querySelector('main');
        if(main){const warning=document.createElement('div');warning.className='notice admin-warning';warning.setAttribute('role','alert');warning.textContent=english?'You are using an administrator account. Avoid using this account for routine production work.':'Vous utilisez un compte administrateur. Évitez d’utiliser ce compte pour les opérations courantes en production.';main.prepend(warning);}
      }
      if(document.body.dataset.page==='calculator'){
        const greeting=document.getElementById('welcome-message'),clock=document.getElementById('live-clock');
        const updateClock=()=>{const now=window.radisNow(),hour=Number(new Intl.DateTimeFormat('en-GB',{timeZone,hour:'2-digit',hourCycle:'h23'}).formatToParts(now).find(part=>part.type==='hour')?.value||0);if(greeting)greeting.textContent=`${hour>=5&&hour<18?(english?'Good morning':'Bonjour'):(english?'Good evening':'Bonsoir')} ${status.user.display_name||status.user.username}`;if(clock)clock.textContent=new Intl.DateTimeFormat(english?'en-GB':'fr-BE',{dateStyle:'medium',timeStyle:'medium',timeZone}).format(now);};
        updateClock();setInterval(updateClock,1000);
      }
      if(nav){
        if(english)for(const link of nav.querySelectorAll('a')){const map={'Nouveau devis':'New quote','Devis':'Quotes','Factures':'Invoices','Stock':'Stock','Budget':'Budget','Alertes':'Alerts','Paramètres':'Settings','Compte':'Account'};if(map[link.textContent])link.textContent=map[link.textContent];}
        let accountLink=nav.querySelector('a[href="/account"]');if(!accountLink){accountLink=document.createElement('a');accountLink.href='/account';nav.insertBefore(accountLink,nav.querySelector('#logout-button'));}accountLink.textContent=`${english?'Account':'Compte'} · ${status.user.display_name||status.user.username}`;
        const applyExternalSiteLinks=sites=>{
          for(const [key,label] of [['manyfold','Manyfold'],['tigerstudio','TigerStudio']]){
            const configuration=sites?.[key];
            let link=nav.querySelector(`[data-external-site="${key}"]`);
            if(!configuration?.enabled||!configuration.url){link?.remove();continue;}
            if(!link){link=document.createElement('a');link.dataset.externalSite=key;link.target='_blank';link.rel='noopener noreferrer';nav.insertBefore(link,accountLink);}
            link.href=configuration.url;link.textContent=label;
            link.setAttribute('aria-label',english?`Open ${label} in a new tab`:`Ouvrir ${label} dans un nouvel onglet`);
          }
        };
        applyExternalSiteLinks(status.external_sites);
        window.radisRefreshExternalSites=async()=>{
          try{const response=await nativeFetch('/api/auth/status',{cache:'no-store'});if(response.ok)applyExternalSiteLinks((await response.json()).external_sites);}catch{}
        };
        if(english&&nav.querySelector('#logout-button'))nav.querySelector('#logout-button').textContent='Sign out';
        for(const link of document.querySelectorAll('[data-access]'))if(!status.user.roles.includes('admin')&&!status.user.roles.includes(link.dataset.access))link.classList.add('hidden');
        for(const link of document.querySelectorAll('[data-access-any]')){const allowed=link.dataset.accessAny.split(',').map(value=>value.trim());if(!status.user.roles.includes('admin')&&!allowed.some(role=>status.user.roles.includes(role)))link.classList.add('hidden');}
        const alertsLink=nav.querySelector('a[href="/notifications"]');if(alertsLink){nativeFetch('/api/notifications',{cache:'no-store'}).then(response=>response.ok?response.json():null).then(result=>{const count=result?.alerts?.length||0;if(count){const badge=document.createElement('span');badge.className='nav-alert-count';badge.textContent=String(count);badge.setAttribute('aria-label',english?`${count} active alerts`:`${count} alertes actives`);alertsLink.append(' ',badge);}}).catch(()=>{});}
        const refreshEmailDeliveryBadges=()=>nativeFetch('/api/email-delivery-alerts',{cache:'no-store'}).then(response=>response.ok?response.json():null).then(result=>{
          for(const [href,countValue,kind] of [['/quotes',result?.quotes||0,'quotes'],['/invoices',result?.invoices||0,'invoices']]){
            const count=Number(countValue)||0,link=nav.querySelector(`a[href="${href}"]`);if(!link)continue;
            let badge=link.querySelector('.nav-email-alert');
            if(!count){badge?.remove();continue;}
            if(!badge){badge=document.createElement('span');badge.className='nav-email-alert';link.append(' ',badge);}
            badge.textContent=String(count);
            badge.setAttribute('aria-label',english?`${count} ${kind==='quotes'?'quote':'invoice'} email issue${count===1?'':'s'} need attention`:`${count} e-mail ${kind==='quotes'?'de devis':'de facture'} à traiter`);
            badge.title=english?'Unresolved email delivery issue':'Échec e-mail non résolu';
          }
        }).catch(()=>{});
        window.radisRefreshEmailDeliveryBadges=refreshEmailDeliveryBadges;refreshEmailDeliveryBadges();
        const logout=nav.querySelector('#logout-button');logout?.addEventListener('click',async()=>{logout.disabled=true;if(status.user.provider==='authentik'){location.assign(`/outpost.goauthentik.io/sign_out?rd=${encodeURIComponent(new URL('/login',location.origin).href)}`);return;}try{await window.fetch('/api/auth/logout',{method:'POST'});}finally{location.assign('/login');}});
      }
      if(status.user.must_change_password&&document.body.dataset.page!=='account')location.replace('/account');
    }catch{resolveAuthReady(null);if(document.body.dataset.page!=='login'&&document.body.dataset.page!=='guest')location.replace('/login');}
  });
})();
