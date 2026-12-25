// Global Subscription Index runtime. Catalog data loads from data/catalog.json
// and is refreshed on open and every 30 minutes.
let BRANDS = {};
let SOURCE_META = {};
let FX = {};
let BUNDLED_FX = {};
let FX_STATUS = {};
let MARKET = {};
let D = {lastUpdated: "", services: []};
let SERVICE_AUDITS = [];
let CAT_ORDER = [];
let CAT_EMOJI = {};
let catalogMeta = {generatedAt: "", checkedAt: ""};
let COUNTRIES = [];
let catalogRefreshPromise = null;
let svc = null;
let ui = null;
let eventsBound = false;

const CATALOG_REFRESH_MS = 30 * 60 * 1000;
const CATALOG_BRANCH = "cursor/auto-update-notify-c6a2";
const CATALOG_URLS = [
  "data/catalog-slim.json",
  `https://raw.githubusercontent.com/SidArthur/subscription-tracker/${CATALOG_BRANCH}/data/catalog-slim.json`,
  "data/catalog.json",
  `https://raw.githubusercontent.com/SidArthur/subscription-tracker/${CATALOG_BRANCH}/data/catalog.json`,
];
const COUNTRY_URLS = [
  "data/countries.json",
  `https://raw.githubusercontent.com/SidArthur/subscription-tracker/${CATALOG_BRANCH}/data/countries.json`,
];
const AUDIT_CACHE = {};

function catalogCheckedLabel(){
  return "Reload catalog";
}

function priceDates(service){
  const dates = [];
  (service?.countries || []).forEach(market => {
    Object.values(market.priceMeta || {}).forEach(meta => {
      const date = meta.recheckedAt || meta.verifiedAt;
      if (date) dates.push(date);
    });
  });
  return dates;
}

function describePriceDates(dates){
  const unique = [...new Set(dates.filter(Boolean))].sort();
  if (!unique.length) return {latest: catalogMeta.checkedAt || D.lastUpdated || "", older: 0, label: "No checked price date"};
  const latest = unique[unique.length - 1];
  const older = dates.filter(date => date && date < latest).length;
  const label = older ? `${latest} · ${older} ${older === 1 ? "price" : "prices"} older` : latest;
  return {latest, older, label};
}

function liveFxActive(){
  return Object.values(FX_STATUS).some(status => status === "Live provider FX" || status === "Cached provider FX");
}

function installCatalog(catalog){
  const previousFx = {...FX};
  const previousStatus = {...FX_STATUS};
  const preserveFx = liveFxActive();
  BRANDS = catalog.brands || {};
  SOURCE_META = catalog.sourceMeta || {};
  BUNDLED_FX = {...(catalog.bundledFx || {})};
  FX = {...BUNDLED_FX};
  FX_STATUS = Object.fromEntries(Object.keys(FX).map(c => [c, c === "USD" ? "USD base" : "Bundled FX; date unverified"]));
  if (preserveFx) {
    Object.entries(previousFx).forEach(([currency, rate]) => {
      const status = previousStatus[currency];
      if (status === "Live provider FX" || status === "Cached provider FX" || currency === "USD") {
        FX[currency] = rate;
        FX_STATUS[currency] = status || FX_STATUS[currency];
      }
    });
  }
  MARKET = catalog.market || {};
  D = cloneData(catalog.catalog || {lastUpdated: "", services: []});
  SERVICE_AUDITS = cloneData(catalog.audits || auditsFromSlim(catalog));
  CAT_ORDER = catalog.catOrder || [];
  CAT_EMOJI = catalog.catEmoji || {};
  catalogMeta = {
    generatedAt: catalog.generatedAt || "",
    checkedAt: catalog.checkedAt || catalog.catalog?.lastUpdated || "",
    updateSummary: catalog.updateSummary || null,
    coverage: catalog.coverage || null
  };
  COUNTRIES = catalog.countries?.countries || COUNTRIES;
}

async function loadCountries(){
  for (const url of COUNTRY_URLS) {
    try {
      const response = await fetch(url, {cache: "no-store"});
      if (!response.ok) continue;
      const data = await response.json();
      if (Array.isArray(data.countries) && data.countries.length) {
        COUNTRIES = data.countries;
        return;
      }
    } catch (error) {}
  }
}

async function fetchCatalogCandidate(url){
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 12000);
  try {
    const response = await fetch(url, {signal: ctrl.signal, cache: "no-store"});
    if (!response.ok) throw new Error("catalog " + response.status);
    const data = await response.json();
    if (!data || !data.catalog) throw new Error("catalog shape");
    if (!Array.isArray(data.audits) && !data.priceIndex) {
      const indexUrls = [
        url.replace("catalog-slim.json", "price-index.json").replace("catalog.json", "price-index.json"),
      ];
      for (const indexUrl of indexUrls) {
        try {
          const indexResponse = await fetch(indexUrl, {cache: "no-store"});
          if (!indexResponse.ok) continue;
          const index = await indexResponse.json();
          data.priceIndex = index.priceIndex;
          data.availabilityIndex = index.availabilityIndex;
          data.auditIndex = index.auditIndex || data.auditIndex;
          break;
        } catch (error) {}
      }
    }
    if (!Array.isArray(data.audits) && !data.priceIndex) throw new Error("catalog shape");
    return data;
  } finally {
    clearTimeout(timer);
  }
}

async function loadNewestCatalog(){
  const catalogs = [];
  for (const url of CATALOG_URLS) {
    try {
      catalogs.push(await fetchCatalogCandidate(url));
      if (url.startsWith("data/")) break;
    } catch (error) {}
  }
  if (!catalogs.length) throw new Error("No price catalog could be loaded");
  catalogs.sort((a, b) => String(b.generatedAt || "").localeCompare(String(a.generatedAt || "")));
  return catalogs[0];
}

function bindAppEvents(){
  if (eventsBound) return;
  eventsBound = true;
  $("serviceSearch").addEventListener("input", e => { ui.serviceSearch = e.target.value; renderServiceNav(); });
  $("countrySearch").addEventListener("input", e => { ui.search = e.target.value; rerenderData(); });
  $("regionFilter").addEventListener("change", e => { ui.region = e.target.value; rerenderData(); });
  $("tierFilter").addEventListener("change", e => { ui.tier = e.target.value; ui.sort = {col: e.target.value || primaryTier().id, dir: "asc"}; rerenderData(); });
  $("periodFilter").addEventListener("change", e => { ui.period = e.target.value; rerenderData(); });
  $("evidenceFilter").addEventListener("change", e => { ui.evidence = e.target.value; rerenderData(); });
  $("displayFilter").addEventListener("change", e => { ui.display = e.target.value; renderResults(); syncURL(); });
  $("availabilityFilter").addEventListener("change", e => { ui.availability = e.target.value; rerenderData(); });
  $("filtersToggle")?.addEventListener("click", () => {
    const bar = $("filterBar");
    const open = bar.classList.toggle("filters-open");
    $("filtersToggle").setAttribute("aria-expanded", open ? "true" : "false");
  });
  document.querySelectorAll(".modal").forEach(modal => modal.addEventListener("click", e => { if (e.target === modal) closeModal(modal.id); }));
  document.addEventListener("keydown", e => { if (e.key === "Escape") { document.querySelectorAll(".modal.open").forEach(m => closeModal(m.id)); toggleSidebar(false); } });
}

function auditsFromSlim(catalog){
  const prices = catalog.priceIndex || {};
  const availability = catalog.availabilityIndex || {};
  const meta = catalog.auditIndex || {};
  return Object.keys({...prices, ...availability, ...meta}).map(id => ({
    id,
    name: meta[id]?.name,
    category: meta[id]?.category,
    emoji: meta[id]?.emoji,
    auditStatus: meta[id]?.auditStatus,
    checkedAt: meta[id]?.checkedAt,
    recheckedAt: meta[id]?.recheckedAt,
    prices: prices[id] || [],
    availability: availability[id] || {},
    sources: [],
    notes: ""
  }));
}

async function loadServiceAudit(serviceId){
  if (AUDIT_CACHE[serviceId]) return AUDIT_CACHE[serviceId];
  const urls = [
    `data/audits/${serviceId}.json`,
    `https://raw.githubusercontent.com/SidArthur/subscription-tracker/${CATALOG_BRANCH}/data/audits/${serviceId}.json`
  ];
  for (const url of urls) {
    try {
      const response = await fetch(url, {cache: "no-store"});
      if (!response.ok) continue;
      const audit = await response.json();
      if (audit && audit.id) {
        AUDIT_CACHE[serviceId] = audit;
        return audit;
      }
    } catch (error) {}
  }
  return null;
}

function applyLoadedCatalog(catalog, announce){
  const previousService = svc?.id;
  installCatalog(catalog);
  applyServiceAudits();
  customData = safeJSON(readCustom(), {services: [], countries: {}});
  if (!Array.isArray(customData.services)) customData.services = [];
  if (!customData.countries || typeof customData.countries !== "object") customData.countries = {};
  hydrateCustomData();
  D.services.forEach(dedupeServiceMarkets);
  const params = new URLSearchParams(location.search);
  svc = D.services.find(s => s.id === (previousService || params.get("service"))) || D.services[0];
  if (!ui) {
    ui = {
      evidence: params.get("evidence") === "verified" ? "verified" : "all",
      serviceSearch: "",
      category: "All",
      search: params.get("q") || "",
      region: params.get("region") || "",
      tier: params.get("tier") || "",
      period: ["billed", "monthly", "annual"].includes(params.get("period")) ? params.get("period") : "monthly",
      display: ["both", "usd", "local"].includes(params.get("display")) ? params.get("display") : "both",
      availability: ["all", "priced", "unavailable", "unchecked"].includes(params.get("availability")) ? params.get("availability") : "priced",
      sort: {col: params.get("tier") || "", dir: "asc"},
      compare: new Set()
    };
  }
  if (ui.tier && !svc.tiers.some(t => t.id === ui.tier)) ui.tier = "";
  if (!ui.sort.col || ui.sort.col === "country") ui.sort = {col: primaryTier().id, dir: "asc"};
  if (ui.region && !REGION_ORDER.includes(ui.region)) ui.region = "";
  bindAppEvents();
  renderApp();
  if (announce) toast("Price catalog refreshed.");
}

async function refreshCatalog(manual=false){
  if (catalogRefreshPromise) return catalogRefreshPromise;
  catalogRefreshPromise = (async () => {
    const catalog = await loadNewestCatalog();
    if (!manual && catalog.generatedAt && catalog.generatedAt === catalogMeta.generatedAt && D.services.length) return;
    applyLoadedCatalog(catalog, manual);
  })();
  try { await catalogRefreshPromise; }
  catch (error) {
    if (manual) toast("The latest price catalog could not be loaded.");
    if (!D.services.length) {
      $("coverageSummary").textContent = "Price catalog unavailable";
      $("snapshotBadge").textContent = "Catalog offline";
    }
  } finally {
    catalogRefreshPromise = null;
  }
}

const CUSTOM_KEY = 'global-subscription-index-custom-v2';
const REGION_ORDER = ['Americas','Europe','Asia-Pacific','Middle East & Africa','Other'];
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const token = value => encodeURIComponent(value).replace(/'/g,'%27');
const slug = value => String(value).toLowerCase().trim().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'');
const safeJSON = (value,fallback) => {try{const parsed=JSON.parse(value);return parsed&&typeof parsed==='object'?parsed:fallback}catch{return fallback}};
const cloneData = value => JSON.parse(JSON.stringify(value));
const readCustom = () => {try{return localStorage.getItem(CUSTOM_KEY)}catch{return null}};
let customData = safeJSON(readCustom(),{services:[],countries:{}});
if(!Array.isArray(customData.services)) customData.services=[];
if(!customData.countries || typeof customData.countries!=='object') customData.countries={};

function brand(id){ return BRANDS[id] || {color:'#5b52e8', bg:'rgba(91,82,232,.10)', emoji:'📋'}; }
const countryKey=name=>({uae:'united arab emirates','united states of america':'united states','türkiye':'turkey'}[String(name).trim().toLowerCase()]||String(name).trim().toLowerCase());
function registryCountry(name){
  const key=countryKey(name);
  return COUNTRIES.find(country=>countryKey(country.name)===key||(country.aliases||[]).some(alias=>countryKey(alias)===key));
}
function applyServiceAudits(){
  const knownMarkets=new Map(D.services.flatMap(s=>s.countries).map(c=>[countryKey(c.c),c]));
  D.services.forEach(s=>s.countries.forEach(c=>{c.priceMeta={};Object.keys(c.p).forEach(id=>c.priceMeta[id]={status:'historical',snapshot:D.lastUpdated,notes:'Historical snapshot; current price and availability not verified.'});}));
  SERVICE_AUDITS.forEach(a=>{
    let service=D.services.find(s=>s.id===a.id);
    if(!service){service={id:a.id,name:a.name,cat:a.category,emoji:a.emoji||'◫',tiers:[],countries:[]};D.services.push(service);}
    service.audit=a;service.name=a.name||service.name;
    (a.prices||[]).forEach(p=>{
      if(p.tierId==='studentstandard'){p={...p,tierId:'student',tierName:'Student'};}
      if(!Number.isFinite(p.amount)||p.amount<0||!p.sourceUrl||!p.verifiedAt)return;
      let tier=service.tiers.find(t=>t.id===p.tierId);
      if(!tier){tier={id:p.tierId,name:p.tierName,billing:p.billing};service.tiers.push(tier);}
      const registered=registryCountry(p.country);
      const countryName=registered?.name||p.country;
      let market=service.countries.find(c=>countryKey(c.c)===countryKey(countryName)&&c.cur===p.currency);
      if(!market){const known=knownMarkets.get(countryKey(countryName))||{};market={c:countryName,fl:registered?.flag||known.fl||'🌐',r:registered?.region||known.r||p.region||'Other',cur:p.currency,sym:p.symbol||registered?.symbol||known.sym||p.currency+' ',p:{},priceMeta:{}};service.countries.push(market);}
      const historical=market.p[tier.id];
      market.p[tier.id]=p.amount;
      market.availabilityStatus='priced';
      market.priceMeta[tier.id]={...p,status:'verified',historicalAmount:historical};
    });
    const availability=a.availability||{};
    COUNTRIES.forEach(country=>{
      const existing=service.countries.find(c=>countryKey(c.c)===countryKey(country.name));
      const record=availability[country.name]||{};
      if(existing&&Object.values(existing.priceMeta||{}).some(meta=>meta.status==='verified')){
        existing.availabilityStatus='priced';
        return;
      }
      const status=record.status==='unavailable'?'unavailable':record.status==='available'?'priced':'unchecked';
      if(existing){existing.availabilityStatus=status;existing.availability=record;return;}
      service.countries.push({c:country.name,fl:country.flag,r:country.region,cur:country.currency,sym:country.symbol,p:{},priceMeta:{},availabilityStatus:status,availability:record});
    });
    [...(a.existingCellAudit||[]),...(a.cellAudit||[]),...(a.unresolvedCells||[])].forEach(cell=>{
      const market=service.countries.find(c=>countryKey(c.c)===countryKey(cell.country)&&(!cell.currency&&!cell.originalCurrency||c.cur===(cell.currency||cell.originalCurrency)));
      const meta=market?.priceMeta?.[cell.tierId];
      if(meta&&meta.status!=='verified'){meta.auditDisposition=cell.status||'unresolved';meta.notes=cell.reason||'Current price could not be independently established; retained historical record.';meta.checkedAt=a.checkedAt;}
    });
  });
}
function markCustomMarket(market){
  const copy=cloneData(market);copy.priceMeta={};copy.priceNotes={};
  Object.keys(copy.p||{}).forEach(id=>copy.priceMeta[id]={status:'custom',notes:'User-entered on this device; not independently verified.'});
  return copy;
}

function hydrateCustomData(){
  customData.services.forEach(saved=>{
    if(!saved?.id)return;
    const existing=D.services.find(s=>s.id===saved.id);
    if(!existing)D.services.push({...cloneData(saved),countries:(saved.countries||[]).map(markCustomMarket)});
    else {
      (saved.tiers||[]).forEach(t=>{if(!existing.tiers.some(current=>current.id===t.id))existing.tiers.push(cloneData(t));});
      existing.countries.push(...(saved.countries||[]).map(markCustomMarket));
    }
  });
  Object.entries(customData.countries).forEach(([serviceId,markets])=>{
    const service=D.services.find(s=>s.id===serviceId);
    if(service && Array.isArray(markets)) service.countries.push(...markets.map(markCustomMarket));
  });
}
function dedupeServiceMarkets(service){
  const unique=new Map();
  service.countries.forEach(market=>{
    const key=countryKey(market.c)+'|'+market.cur;
    if(unique.has(key)){
      const current=unique.get(key);
      unique.set(key,{...current,...market,p:{...current.p,...market.p},priceMeta:{...current.priceMeta,...market.priceMeta},priceNotes:{...current.priceNotes,...market.priceNotes}});
    } else unique.set(key,market);
  });
  service.countries=[...unique.values()];
}


// ── CALCULATION HELPERS ──────────────────────────────────────────────────
const toUSD=(price,cur)=>Number.isFinite(price)&&Number.isFinite(FX[cur])&&FX[cur]>0?price*FX[cur]:null;
const normalizeLocal=(price,tier)=>ui.period==='monthly'&&tier.billing==='annual'?price/12:ui.period==='annual'&&tier.billing==='monthly'?price*12:price;
const effectiveTier=(market,tier)=>({...tier,billing:market.priceMeta?.[tier.id]?.billing||tier.billing});
const normalizedUSD=(market,tier)=>market.p[tier.id]==null?null:toUSD(normalizeLocal(market.p[tier.id],effectiveTier(market,tier)),market.cur);
const usdFormat=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:2});
const numberFormat=new Intl.NumberFormat('en-US',{maximumFractionDigits:2});
const formatUSD=value=>Number.isFinite(value)?usdFormat.format(value):'FX unavailable';
const formatLocal=(market,value)=>`${market.sym}${numberFormat.format(value)} ${market.cur}`;
const billingSuffix=billing=>billing==='annual'?'/yr':billing==='monthly'||!billing?'/mo':billing==='every 4 weeks'?'/4 wk':billing==='weekly'?'/wk':billing==='quarterly'?'/qtr':billing==='seasonal'?'/season':`/${billing}`;
const periodSuffix=tier=>ui.period==='monthly'&&(!tier.billing||tier.billing==='monthly')?'/mo':ui.period==='annual'&&tier.billing==='annual'?'/yr':billingSuffix(tier.billing);
const billedSuffix=tier=>billingSuffix(tier.billing);
const median=values=>{if(!values.length)return null;const s=[...values].sort((a,b)=>a-b),m=Math.floor(s.length/2);return s.length%2?s[m]:(s[m-1]+s[m])/2};
const nearly=(a,b)=>Number.isFinite(a)&&Number.isFinite(b)&&Math.abs(a-b)<0.001;
const persistCustom=()=>{try{localStorage.setItem(CUSTOM_KEY,JSON.stringify(customData))}catch{toast('This browser blocked local saving.')}};

const marketKey=c=>c.c+'|'+c.cur;
function visibleTiers(){return ui.tier?svc.tiers.filter(t=>t.id===ui.tier):svc.tiers}
function marketAvailability(market){
  if(market.availabilityStatus)return market.availabilityStatus;
  if(visibleTiers().some(tier=>verifiedPrice(market,tier)))return 'priced';
  return 'unchecked';
}
function filteredMarkets(){
  const q=ui.search.trim().toLowerCase();
  return svc.countries.filter(c=>{
    const availability=marketAvailability(c);
    return (!q||c.c.toLowerCase().includes(q)||c.cur.toLowerCase().includes(q))&&(!ui.region||c.r===ui.region)&&(ui.availability==='all'||ui.availability===availability)&&(ui.evidence!=='verified'||availability!=='priced'||visibleTiers().some(t=>verifiedPrice(c,t)));
  });
}
function primaryTier(){return svc.tiers.find(t=>t.id===ui.tier)||svc.tiers.find(t=>svc.countries.some(c=>comparisonKey(c,t)))||svc.tiers[0]||{id:'unverified',name:'No verified plan',billing:'monthly'}}
function priceMeta(market,tier){return market.priceMeta?.[tier.id]||{status:'historical'};}
function verifiedPrice(market,tier){const m=priceMeta(market,tier);return m.status==='verified'&&m.sourceUrl&&m.verifiedAt;}
function comparisonKey(market,tier){return comparisonValue(market,tier)==null?null:tier.id;}
function comparisonValue(market,tier){
  if(!verifiedPrice(market,tier))return null;
  const meta=priceMeta(market,tier);
  if(meta.excludeFromNewSubscriberRanking||meta.priceKind==='addon')return null;
  return normalizedUSD(market,effectiveTier(market,tier));
}
function differenceNote(market,tier){
  const meta=priceMeta(market,tier);
  const us=svc.countries.find(country=>country.c==='United States');
  const reference=us?priceMeta(us,tier):null;
  const bits=[];
  if(reference&&meta.eligibility&&reference.eligibility&&meta.eligibility!==reference.eligibility)bits.push(meta.eligibility);
  if(/audiobook/i.test(meta.notes||'')||/audiobook/i.test(meta.eligibility||''))bits.push('Plan differs');
  return bits[0]||'';
}
function safeLink(url){try{const u=new URL(url);return u.protocol==='https:'?esc(u.href):''}catch{return ''}}
function priceStatusHTML(market,tier){
  const m=priceMeta(market,tier),verified=verifiedPrice(market,tier),url=safeLink(m.sourceUrl);
  const checked=m.recheckedAt||m.verifiedAt;
  if(!verified)return `<div class="price-local">${m.status==='custom'?'User-entered':'Not verified'}</div>`;
  const label=`✓ ${esc(checked||'')}`;
  return `<div class="price-check">${url?`<a href="${url}" target="_blank" rel="noreferrer" data-audit="${esc(svc.id)}" data-tier="${esc(tier.id)}" data-country="${esc(market.c)}">${label}</a>`:label}</div>`;
}
function detailText(market,tier){
  const m=priceMeta(market,tier);
  return [m.channel,m.tax==='included'?'Tax included':m.tax==='excluded'?'Tax extra':'',m.eligibility,m.commitment,m.notes].filter(Boolean).join(' · ');
}
function marketRanges(markets,tiers){
  const ranges={};
  tiers.forEach(t=>{const values=markets.map(c=>comparisonValue(c,t)).filter(Number.isFinite);ranges[t.id]={min:values.length?Math.min(...values):null,max:values.length?Math.max(...values):null};});
  return ranges;
}
function sortedMarkets(markets){
  const {col,dir}=ui.sort,mult=dir==='asc'?1:-1;
  return [...markets].sort((a,b)=>{
    if(col==='country') return mult*a.c.localeCompare(b.c);
    if(col==='region') return mult*(REGION_ORDER.indexOf(a.r)-REGION_ORDER.indexOf(b.r)||a.c.localeCompare(b.c));
    const tier=svc.tiers.find(t=>t.id===col)||primaryTier();
    const av=normalizedUSD(a,tier),bv=normalizedUSD(b,tier);
    if(av==null&&bv==null)return a.c.localeCompare(b.c);if(av==null)return 1;if(bv==null)return -1;
    return mult*(av-bv);
  });
}
function referencePrice(tier){const us=svc.countries.find(c=>c.c==='United States');return us?comparisonValue(us,tier):null}
function deltaHTML(value,tier,market){
  if(!Number.isFinite(comparisonValue(market,tier)))return '';
  const ref=referencePrice(tier);if(!Number.isFinite(ref)||!ref||nearly(value,ref))return '';
  const pct=(value/ref-1)*100,cls=pct<0?'lower':'higher';
  return `<div class="price-delta ${cls}">${pct<0?'↓':'↑'} ${Math.abs(pct).toFixed(0)}% vs US advertised</div>`;
}
function priceHTML(market,tier,ranges){
  const availability=marketAvailability(market);
  const verified=verifiedPrice(market,tier);
  if(!verified&&availability==='unavailable'){
    const checked=market.availability?.checkedAt?` · checked ${esc(market.availability.checkedAt)}`:'';
    const url=safeLink(market.availability?.sourceUrl);
    const historical=market.p[tier.id]!=null?`<div class="price-local">Earlier record kept, not a current offer</div>`:'';
    return `<div class="status-unavailable">Unavailable in this country${checked}</div>${historical}${url?`<div class="price-local"><a href="${url}" target="_blank" rel="noreferrer">Official source ↗</a></div>`:''}`;
  }
  if(!verified&&availability==='unchecked'&&market.p[tier.id]==null)return '<div class="status-unchecked">Not yet checked</div>';
  if(ui.evidence==='verified'&&!verifiedPrice(market,tier))return '<span class="na">Unverified price hidden</span>';
  const raw=market.p[tier.id];if(raw==null)return '<span class="na">No official price for this plan</span>';
  tier=effectiveTier(market,tier);
  const note=verifiedPrice(market,tier)?null:market.priceNotes?.[tier.id];
  const local=normalizeLocal(raw,tier),usd=toUSD(local,market.cur),range=ranges[tier.id];
  const comparable=comparisonValue(market,tier);
  const cls=comparable!=null&&nearly(usd,range.min)?'price-best':comparable!=null&&nearly(usd,range.max)?'price-high':'';
  let main,secondary;
  if(ui.display==='local'){main=`${formatLocal(market,local)}${periodSuffix(tier)}`;secondary=`${formatUSD(usd)} USD equivalent`;}
  else {main=`${formatUSD(usd)}${periodSuffix(tier)}`;secondary=ui.display==='both'?`${formatLocal(market,raw)}${billedSuffix(tier)}`:'';}
  const diff=differenceNote(market,tier);
  return `<div class="${cls}"><div class="price-main">${main}</div>${secondary?`<div class="price-local">${secondary}</div>`:''}${priceStatusHTML(market,tier)}${diff?`<div class="price-diff">${esc(diff)}</div>`:''}${note?`<div class="price-local">${esc(note)}</div>`:''}</div>`;
}

// ── PRODUCT RENDERING ────────────────────────────────────────────────────
function setBrand(){const b=brand(svc.id);document.documentElement.style.setProperty('--brand',b.color);document.documentElement.style.setProperty('--brand-bg',b.bg)}
function renderCoverage(){
  const entries=D.services.reduce((sum,s)=>sum+s.countries.length,0);
  const currencies=new Set(D.services.flatMap(s=>s.countries.map(c=>c.cur))).size;
  const verified=D.services.reduce((n,s)=>n+s.countries.reduce((n,c)=>n+Object.values(c.priceMeta||{}).filter(m=>m.status==='verified').length,0),0);
  const restricted=D.services.reduce((n,s)=>n+s.countries.reduce((n,c)=>n+Object.values(c.priceMeta||{}).filter(m=>m.status==='verified'&&(m.excludeFromNewSubscriberRanking||m.priceKind==='addon')).length,0),0);
  const coverage=catalogMeta.coverage||{};
  const un=coverage.unMembersWithAnyOfficialPrice;
  const pairs=coverage.serviceCountryPairs||{};
  const countryLine=un?` · <b>${un}/${coverage.unMembers||193}</b> UN members priced`:'';
  $('coverageSummary').innerHTML=`<b>${D.services.length}</b> services <span>·</span> <b>${verified.toLocaleString()}</b> verified prices${countryLine}`;
  $('snapshotBadge').textContent=catalogCheckedLabel();
  renderPriceDate();
}
function renderPriceDate(service){
  const dates=priceDates(service||null);
  const catalogDates=D.services.flatMap(item=>priceDates(item));
  const catalogDate=describePriceDates(catalogDates);
  const serviceDate=service?describePriceDates(priceDates(service)):catalogDate;
  const shown=service?serviceDate:catalogDate;
  $('priceDateValue').textContent=shown.latest||'date unavailable';
  $('priceDateDetail').textContent=shown.older?`${shown.older} ${shown.older===1?'price is':'prices are'} older than ${shown.latest}`:(catalogDate.latest?`Catalog checked ${catalogDate.latest}`:'');
}
function coverageLabel(service){
  if(service.audit)return `${service.countries.reduce((n,c)=>n+Object.values(c.priceMeta||{}).filter(m=>m.status==='verified').length,0)} verified prices`;
  if(service.countries.length>=30)return 'Historical market coverage';
  if(service.countries.length>=5)return 'Historical selected markets';
  if(service.countries.length===1)return `${service.countries[0].c} price tracked`;
  return 'Early market coverage';
}
function renderServiceNav(){
  const categories=['All',...CAT_ORDER.filter(cat=>D.services.some(s=>s.cat===cat))];
  $('categoryList').innerHTML=categories.map(cat=>`<button class="cat-pill${ui.category===cat?' active':''}" type="button" onclick="setCategory('${esc(cat)}')">${cat==='All'?'◎':CAT_EMOJI[cat]||'◫'} ${esc(cat)}</button>`).join('');
  const q=ui.serviceSearch.toLowerCase();
  const services=D.services.filter(s=>(ui.category==='All'||s.cat===ui.category)&&(!q||s.name.toLowerCase().includes(q)));
  const serviceButton=s=>{const priced=s.countries.filter(c=>c.availabilityStatus==='priced'||Object.values(c.priceMeta||{}).some(m=>m.status==='verified')).length;return `<button class="service-tab${s.id===svc.id?' active':''}" type="button" onclick="selectService('${s.id}')"><span class="service-icon">${esc(s.emoji)}</span><span class="service-copy"><b>${esc(s.name)}</b><small>${priced} priced · ${s.tiers.length} ${s.tiers.length===1?'plan':'plans'}</small></span></button>`;};
  const knownCats=new Set(CAT_ORDER);
  const groups=[...CAT_ORDER.map(cat=>({cat,services:services.filter(s=>s.cat===cat)})),{cat:'Other',services:services.filter(s=>!knownCats.has(s.cat))}].filter(group=>group.services.length);
  $('serviceList').innerHTML=groups.length?groups.map(group=>`<section class="service-group" aria-label="${esc(group.cat)} services"><div class="service-group-head"><span>${CAT_EMOJI[group.cat]||'◫'} ${esc(group.cat)}</span><span>${group.services.length}</span></div>${group.services.map(serviceButton).join('')}</section>`).join(''):`<div class="empty-state"><p>No services found.</p></div>`;
}
function huluSourcesHTML(){
  return `<details class="service-notes"><summary>Hulu availability and sources</summary><p><strong>Availability.</strong> US Hulu is limited to the United States, with Puerto Rico and eligible US military-base exceptions. Hulu Japan works only in Japan and requires a separate account.</p><p><strong>Source notes.</strong> <a href="https://help.hulu.com/article/hulu-how-much-does-hulu-cost?cmp=11961" target="_blank" rel="noreferrer">US Premium price</a> · <a href="https://www.hulu.com/premium-no-ads?cmp=9224" target="_blank" rel="noreferrer">US With Ads price</a> · <a href="https://www.hulu.com/live-tv" target="_blank" rel="noreferrer">US Live TV regular price</a> · <a href="https://help.hulu.com/article/hulu-getting-started" target="_blank" rel="noreferrer">US availability</a> · <a href="https://news.hulu.jp/hulu_svod_rev_2026/" target="_blank" rel="noreferrer">Japan prices</a> · <a href="https://www.hulu.jp/about/" target="_blank" rel="noreferrer">Japan service</a>.</p></details>`;
}
function auditSummaryHTML(){
  const audit=svc.audit,verified=svc.countries.reduce((n,c)=>n+Object.values(c.priceMeta||{}).filter(m=>m.status==='verified').length,0),total=svc.countries.reduce((n,c)=>n+Object.keys(c.p).length,0);
  const restricted=svc.countries.reduce((n,c)=>n+Object.values(c.priceMeta||{}).filter(m=>m.status==='verified'&&(m.excludeFromNewSubscriberRanking||m.priceKind==='addon')).length,0);
  const sources=[...new Map((audit?.sources||[]).map(s=>[s.url,s])).values()].map(s=>{const url=safeLink(s.url);return url?`<a href="${url}" target="_blank" rel="noreferrer">${esc(s.title||'Source')} ↗</a>`:''}).filter(Boolean).join(' · ');
  return `<details class="audit-summary" data-service="${esc(svc.id)}"><summary>Evidence audit: ${verified} verified / ${total} recorded prices${audit?' · '+esc(audit.auditStatus):' · pending verification'}</summary><div class="audit-body"><p>Open this section to load the source notes for ${esc(svc.name)}.</p></div></details>`;
}
async function fillAuditDetails(details){
  const body=details.querySelector('.audit-body');
  if(!body||details.dataset.loaded==='1')return;
  const audit=await loadServiceAudit(svc.id);
  if(audit){
    svc.audit={...(svc.audit||{}),...audit};
    const uniqueSources=[...new Map((audit.sources||[]).map(s=>[s.url,s])).values()];
    const sources=uniqueSources.slice(0,8).map(s=>{const url=safeLink(s.url);if(!url)return '';let label=s.title||'Source';try{const parsed=new URL(s.url);label=`${parsed.hostname.replace(/^www\./,'')}${parsed.pathname==='/'?'':parsed.pathname}`;}catch(error){}return `<a href="${url}" target="_blank" rel="noreferrer">${esc(label)} ↗</a>`;}).filter(Boolean).join(' · ');
    const extra=uniqueSources.length>8?` · ${uniqueSources.length-8} more official sources`:'';
    body.innerHTML=`<p>${esc(audit.notes||'No current source review is recorded.')}</p>${sources?`<p>${sources}${extra}</p>`:''}<p>Rankings compare verified direct-web prices for the selected plan, converted to monthly US dollars.</p>`;
  } else body.innerHTML='<p>The evidence file could not be loaded.</p>';
  details.dataset.loaded='1';
}
function renderHero(){
  const source=SOURCE_META[svc.id]||svc.audit?.sources?.[0],regions=new Set(svc.countries.map(c=>c.r)).size,currencies=new Set(svc.countries.map(c=>c.cur)).size;
  const sourceButton=source&&safeLink(source.url)?`<a class="btn btn-secondary" href="${safeLink(source.url)}" target="_blank" rel="noreferrer">Official pricing ↗</a>`:'';
  const dates=describePriceDates(priceDates(svc));
  const statusLabel={unconfirmed:'Not yet confirmed',discontinued:'Discontinued',free:'Free','no platform price':'No platform price'}[svc.audit?.auditStatus];
  const unconfirmed=Boolean(statusLabel)&&!svc.countries.some(c=>Object.values(c.priceMeta||{}).some(meta=>meta.status==='verified'));
  const priced=svc.countries.filter(c=>marketAvailability(c)==='priced').length;
  const unavailable=svc.countries.filter(c=>marketAvailability(c)==='unavailable').length;
  const unchecked=svc.countries.filter(c=>marketAvailability(c)==='unchecked').length;
  const description=unconfirmed?esc(svc.audit?.notes||'Price not yet confirmed.'):(svc.description?esc(svc.description):'Official prices are shown with their checked date. Countries without an official price stay marked unavailable or not yet checked.');
  $('serviceHero').innerHTML=`<div class="hero-copy"><div class="eyebrow">${esc(svc.cat)} price index</div><div class="hero-title-row"><div class="hero-service-icon">${esc(svc.emoji)}</div><h1 id="serviceTitle">${esc(svc.name)}</h1></div><details class="service-notes"><summary>Service notes</summary><p class="hero-description">${description}</p></details>${svc.id==='hulu'?huluSourcesHTML():''}${auditSummaryHTML()}<div class="hero-meta"><span class="hero-chip">🌍 ${priced} priced</span><span class="hero-chip">⊘ ${unavailable} unavailable</span><span class="hero-chip">? ${unchecked} not yet checked</span><span class="hero-chip">◫ ${svc.tiers.length} ${svc.tiers.length===1?'paid plan':'paid plans'}</span><span class="hero-chip">◌ ${regions} ${regions===1?'region':'regions'}</span><span class="hero-chip">¤ ${currencies} ${currencies===1?'currency':'currencies'}</span></div></div><div class="hero-actions">${sourceButton}</div>`;
  const auditDetails=$('serviceHero').querySelector('.audit-summary');
  auditDetails?.addEventListener('toggle',()=>{if(auditDetails.open)fillAuditDetails(auditDetails);});
  renderPriceDate(svc);
}
function renderMetrics(){
  const markets=filteredMarkets(),tier=primaryTier();
  const priced=markets.map(c=>({market:c,value:comparisonValue(c,tier)})).filter(x=>Number.isFinite(x.value)).sort((a,b)=>a.value-b.value);
  const low=priced[0],high=priced[priced.length-1],mid=median(priced.map(x=>x.value)),spread=low&&high&&low.value?high.value/low.value:null;
  const plan=esc(tier?.name||'Selected plan');
  $('metricGrid').innerHTML=`
    <article class="metric-card cheapest"><div class="metric-label"><span>Lowest advertised price</span><span class="metric-badge">↓</span></div><div class="metric-value">${low?`${esc(low.market.fl)} ${formatUSD(low.value)}`:'—'}</div><div class="metric-detail">${low?`${esc(low.market.c)} · ${plan}`:'No matching price'}</div></article>
    <article class="metric-card priciest"><div class="metric-label"><span>Highest advertised price</span><span class="metric-badge">↑</span></div><div class="metric-value">${high?`${esc(high.market.fl)} ${formatUSD(high.value)}`:'—'}</div><div class="metric-detail">${high?`${esc(high.market.c)} · ${plan}`:'No matching price'}</div></article>
    <article class="metric-card"><div class="metric-label"><span>Median advertised price</span><span class="metric-badge">≈</span></div><div class="metric-value">${mid!=null?formatUSD(mid):'—'}</div><div class="metric-detail">Across ${priced.length} verified eligible markets</div></article>
    <article class="metric-card"><div class="metric-label"><span>Advertised spread</span><span class="metric-badge">↔</span></div><div class="metric-value">${spread?`${spread.toFixed(1)}×`:'—'}</div><div class="metric-detail">Highest price ÷ lowest price</div></article>`;
}
function renderTierFilter(){
  $('tierFilter').innerHTML='<option value="">All plans</option>'+svc.tiers.map(t=>`<option value="${t.id}"${ui.tier===t.id?' selected':''}>${esc(t.name)}</option>`).join('');
  $('evidenceFilter').value=ui.evidence;$('periodFilter').value=ui.period;$('displayFilter').value=ui.display;$('regionFilter').value=ui.region;$('countrySearch').value=ui.search;$('availabilityFilter').value=ui.availability||'all';
}
function renderResults(){
  const tiers=visibleTiers(),markets=filteredMarkets(),ranges=marketRanges(markets,tiers),sorted=sortedMarkets(markets),rankTier=primaryTier();
  const ranked=[...markets].filter(c=>comparisonValue(c,rankTier)!=null).sort((a,b)=>comparisonValue(a,rankTier)-comparisonValue(b,rankTier));
  const ranks=new Map(ranked.map((c,i)=>[marketKey(c),i+1]));
  $('workspaceSubtitle').textContent=`${svc.name} · ${ui.period==='monthly'?'monthly equivalents':ui.period==='annual'?'annual equivalents':'published billing periods'}`;
  const viewDates=describePriceDates(sorted.flatMap(market=>Object.values(market.priceMeta||{}).map(meta=>meta.recheckedAt||meta.verifiedAt).filter(Boolean)));
  $('resultsMeta').innerHTML=`<span><b>${sorted.length}</b> of ${svc.countries.length} countries</span><span>Prices as of <b>${esc(viewDates.latest||'—')}</b>${viewDates.older?` · ${viewDates.older} older`:''}</span><div class="legend"><span><i class="legend-dot green"></i>Lowest</span><span><i class="legend-dot red"></i>Highest</span></div>`;
  $('thead').innerHTML=`<tr><th class="no-sort compare-cell"><span class="sr-only">Compare</span></th><th class="no-sort">Rank</th><th onclick="setSort('country')" class="${ui.sort.col==='country'?'s'+ui.sort.dir:''}">Market</th><th onclick="setSort('region')" class="${ui.sort.col==='region'?'s'+ui.sort.dir:''}">Region</th>${tiers.map(t=>`<th onclick="setSort('${t.id}')" class="${ui.sort.col===t.id?'s'+ui.sort.dir:''}">${esc(t.name)}<span class="billing-note">${ui.period==='billed'?'see price billing notes':ui.period==='monthly'?'monthly equivalent':'annual equivalent'}</span></th>`).join('')}</tr>`;
  if(!sorted.length){
    const empty=`<div class="empty-state"><div class="empty-icon">⌕</div><h3>No markets found</h3><p>Try a different country, currency, region, or plan.</p></div>`;
    $('tbody').innerHTML=`<tr><td colspan="${tiers.length+4}">${empty}</td></tr>`;$('mobileCards').innerHTML=empty;renderCompareDock();return;
  }
  $('tbody').innerHTML=sorted.map(c=>{
    const unavailable=marketAvailability(c)==='unavailable'&&!tiers.some(t=>verifiedPrice(c,t));
    const checked=c.availability?.checkedAt?` · checked ${esc(c.availability.checkedAt)}`:'';
    const url=safeLink(c.availability?.sourceUrl);
    const priceCells=unavailable?`<td class="price-cell unavailable-merge" colspan="${tiers.length}">Unavailable${checked}${url?` · <a href="${url}" target="_blank" rel="noreferrer">Source ↗</a>`:''}</td>`:tiers.map(t=>`<td class="price-cell">${priceHTML(c,t,ranges)}</td>`).join('');
    return `<tr><td class="compare-cell"><input class="check" type="checkbox" aria-label="Compare ${esc(c.c)}" ${ui.compare.has(marketKey(c))?'checked':''} onchange="toggleCompare(decodeURIComponent('${token(marketKey(c))}'),this.checked)"></td><td><span class="rank">${ranks.get(marketKey(c))||'—'}</span></td><td><div class="country-cell"><span class="flag">${esc(c.fl)}</span><span><span class="country-name">${esc(c.c)} · ${esc(c.cur)}</span></span></div></td><td><span class="region-tag">${esc(c.r)}</span></td>${priceCells}</tr>`;
  }).join('');
  $('mobileCards').innerHTML=sorted.map(c=>{
    const unavailable=marketAvailability(c)==='unavailable'&&!tiers.some(t=>verifiedPrice(c,t));
    const checked=c.availability?.checkedAt?` · checked ${esc(c.availability.checkedAt)}`:'';
    const url=safeLink(c.availability?.sourceUrl);
    const body=unavailable?`<div class="unavailable-merge">Unavailable${checked}${url?` · <a href="${url}" target="_blank" rel="noreferrer">Source ↗</a>`:''}</div>`:tiers.map(t=>`<div class="market-tier"><div class="market-tier-name">${esc(t.name)}</div><div class="market-tier-price">${priceHTML(c,t,ranges)}</div></div>`).join('');
    return `<article class="market-card"><div class="market-card-head"><div class="market-card-country"><span class="flag">${esc(c.fl)}</span><span><b>#${ranks.get(marketKey(c))||'—'} ${esc(c.c)} · ${esc(c.cur)}</b><small>${esc(c.r)}</small></span></div><input class="check" type="checkbox" aria-label="Compare ${esc(c.c)}" ${ui.compare.has(marketKey(c))?'checked':''} onchange="toggleCompare(decodeURIComponent('${token(marketKey(c))}'),this.checked)"></div>${body}</article>`;
  }).join('');
  document.querySelectorAll('[data-audit]').forEach(link=>{
    const open=async event=>{
      const audit=await loadServiceAudit(link.dataset.audit);
      const price=(audit?.prices||[]).find(item=>item.country===link.dataset.country&&item.tierId===link.dataset.tier);
      showDetail(link, price?[price.channel,price.tax,price.eligibility,price.commitment,price.notes].filter(Boolean).join(' · '):'Source details load from the evidence file.');
    };
    link.addEventListener('mouseenter', open);
    link.addEventListener('click', open);
  });
  renderCompareDock();
}
function renderApp(){setBrand();renderCoverage();renderServiceNav();renderTierFilter();renderHero();renderMetrics();renderResults();syncURL()}

// ── INTERACTIONS ─────────────────────────────────────────────────────────
function selectService(id){const next=D.services.find(s=>s.id===id);if(!next)return;svc=next;ui.tier='';ui.sort={col:primaryTier().id,dir:'asc'};ui.compare.clear();setBrand();renderApp();toggleSidebar(false)}
function showDetail(anchor,text){
  document.querySelector('.detail-pop')?.remove();
  const pop=document.createElement('div');
  pop.className='detail-pop';
  pop.textContent=text||'No extra billing details.';
  document.body.appendChild(pop);
  const box=anchor.getBoundingClientRect();
  pop.style.left=`${Math.min(box.left, window.innerWidth-300)}px`;
  pop.style.top=`${box.bottom+8}px`;
  setTimeout(()=>pop.remove(),4000);
}
function setCategory(cat){ui.category=cat;renderServiceNav()}
function setSort(col){ui.sort=ui.sort.col===col?{col,dir:ui.sort.dir==='asc'?'desc':'asc'}:{col,dir:'asc'};renderResults()}
function rerenderData(){renderMetrics();renderResults();syncURL()}
function toggleSidebar(open){$('sidebar').classList.toggle('open',open);$('mobileOverlay').classList.toggle('show',open)}
function toggleCompare(name,checked){
  if(checked&&ui.compare.size>=4&&!ui.compare.has(name)){toast('Compare up to four markets at a time.');renderResults();return}
  checked?ui.compare.add(name):ui.compare.delete(name);renderResults();
}
function clearCompare(){ui.compare.clear();renderResults();closeModal('moCompare')}
function renderCompareDock(){$('compareDock').classList.toggle('show',ui.compare.size>0);$('compareCount').textContent=`${ui.compare.size} ${ui.compare.size===1?'market':'markets'} selected`}
function openCompare(){
  const markets=[...ui.compare].map(key=>svc.countries.find(c=>marketKey(c)===key)).filter(Boolean),tiers=svc.tiers,ranges=marketRanges(markets,tiers);
  if(markets.length<2){toast('Select at least two markets to compare.');return}
  $('compareSubtitle').textContent=`${svc.name} · ${ui.period==='monthly'?'monthly equivalents':ui.period==='annual'?'annual equivalents':'published billing'}`;
  $('compareGrid').innerHTML=markets.map(c=>`<article class="compare-market"><h3><span class="flag">${esc(c.fl)}</span>${esc(c.c)}</h3>${tiers.map(t=>`<div class="compare-tier"><span>${esc(t.name)}</span><b>${c.p[t.id]==null?'Not tracked':formatUSD(normalizedUSD(c,t))+periodSuffix(effectiveTier(c,t))}</b>${c.p[t.id]!=null?priceStatusHTML(c,t):''}</div>`).join('')}</article>`).join('');
  openModal('moCompare');
}
function syncURL(){
  const p=new URLSearchParams();p.set('service',svc.id);if(ui.evidence==='verified')p.set('evidence','verified');if(ui.search)p.set('q',ui.search);if(ui.region)p.set('region',ui.region);if(ui.tier)p.set('tier',ui.tier);if(ui.period!=='monthly')p.set('period',ui.period);if(ui.display!=='both')p.set('display',ui.display);if(ui.availability&&ui.availability!=='priced')p.set('availability',ui.availability);
  history.replaceState(null,'',`${location.pathname}?${p.toString()}`);
}
async function shareView(){
  syncURL();const data={title:`${svc.name} global price comparison`,text:`Compare ${svc.name} prices across ${svc.countries.length} markets.`,url:location.href};
  try{if(navigator.share){await navigator.share(data);return}await navigator.clipboard.writeText(location.href);toast('Share link copied.')}catch(err){if(err.name!=='AbortError')toast('Copy the URL from your browser to share.')}
}
function exportCSV(){
  const headings=['Service','Country','Region','Currency','Plan','Billed local amount','Billing period','Normalized local amount','Normalized USD amount','Display period','Verification status','Verified at','Source URL','Tax','Billing channel','Eligibility','Commitment','Equivalence group','FX status','Notes'];
  const rows=sortedMarkets(filteredMarkets()).flatMap(c=>visibleTiers().filter(t=>c.p[t.id]!=null&&(ui.evidence!=='verified'||verifiedPrice(c,t))).map(t=>{const m=priceMeta(c,t),effective=effectiveTier(c,t),usd=normalizedUSD(c,t);return [svc.name,c.c,c.r,c.cur,m.tierName||t.name,c.p[t.id],effective.billing,normalizeLocal(c.p[t.id],effective),Number.isFinite(usd)?usd.toFixed(2):'',ui.period,m.status,m.verifiedAt||'',m.sourceUrl||'',m.tax||'unknown',m.channel||'',m.eligibility||'',m.commitment||'',m.equivalenceKey||'',FX_STATUS[c.cur]||'FX unavailable',m.notes||''];}));
  const csv=[headings,...rows].map(row=>row.map(value=>`"${String(value).replace(/"/g,'""')}"`).join(',')).join('\n');
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));a.download=`${svc.id}-global-prices.csv`;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),500);toast('CSV exported with evidence and billing context.');
}

let toastTimer;
function toast(message){clearTimeout(toastTimer);$('toast').textContent=message;$('toast').classList.add('show');toastTimer=setTimeout(()=>$('toast').classList.remove('show'),2400)}

// ── MODALS AND LOCAL ADDITIONS ───────────────────────────────────────────
function openModal(id){$(id).classList.add('open');setTimeout(()=>$(id).querySelector('input,select,button')?.focus(),40)}
function closeModal(id){$(id).classList.remove('open')}
function addTierRow(){const row=document.createElement('div');row.className='tier-row';row.innerHTML='<input placeholder="Plan name" class="ti-name" type="text"><select class="ti-bill"><option value="monthly">Monthly</option><option value="annual">Annual</option></select><button class="remove-btn" type="button" onclick="removeTier(this)" aria-label="Remove plan">×</button>';$('ns-tiers').appendChild(row)}
function removeTier(btn){if(document.querySelectorAll('#ns-tiers .tier-row').length>1)btn.parentElement.remove();else toast('A service needs at least one paid plan.')}
function openAddService(){$('ns-name').value='';$('ns-emoji').value='';$('ns-tiers').innerHTML='<div class="tier-row"><input placeholder="Plan name" class="ti-name" type="text"><select class="ti-bill"><option value="monthly">Monthly</option><option value="annual">Annual</option></select><button class="remove-btn" type="button" onclick="removeTier(this)" aria-label="Remove plan">×</button></div>';openModal('moService')}
function saveService(){
  const name=$('ns-name').value.trim(),emoji=$('ns-emoji').value.trim()||'◫',cat=$('ns-cat').value;
  const tiers=[...document.querySelectorAll('#ns-tiers .tier-row')].map(row=>{const tierName=row.querySelector('.ti-name').value.trim();return{id:slug(tierName),name:tierName,billing:row.querySelector('.ti-bill').value}}).filter(t=>t.name);
  if(!name||!tiers.length){toast('Add a service name and at least one paid plan.');return}
  let id=slug(name)||`custom-${Date.now()}`;if(D.services.some(s=>s.id===id))id=`${id}-${Date.now()}`;
  const service={id,name,emoji,cat,tiers,countries:[]};customData.services.push(cloneData(service));D.services.push(service);persistCustom();closeModal('moService');selectService(id);toast(`${name} added on this device.`);
}
function openAddCountry(){
  $('moCountryTitle').textContent=`Add ${svc.name} market`;
  ['nc-name','nc-flag','nc-curr','nc-sym'].forEach(id=>$(id).value='');
  $('nc-prices').innerHTML=svc.tiers.map(t=>`<div class="field-group"><label>${esc(t.name)} · ${t.billing}</label><input class="nc-price" data-tier="${t.id}" placeholder="0.00" type="number" min="0" step="0.01"></div>`).join('');openModal('moCountry');
}
function saveCountry(){
  const name=$('nc-name').value.trim(),fl=$('nc-flag').value.trim()||'🏳️',r=$('nc-region').value,cur=$('nc-curr').value.trim().toUpperCase()||'USD',sym=$('nc-sym').value.trim()||'$';
  if(!name){toast('Add a country name.');return}
  const p={};document.querySelectorAll('.nc-price').forEach(input=>{const value=Number(input.value);if(value>0)p[input.dataset.tier]=value});
  if(!Object.keys(p).length){toast('Add at least one published plan price.');return}
  const market=markCustomMarket({c:name,fl,r,cur,sym,p});
  customData.countries[svc.id]=customData.countries[svc.id]||[];
  const savedIndex=customData.countries[svc.id].findIndex(c=>c.c.toLowerCase()===name.toLowerCase()&&String(c.cur||"").toUpperCase()===cur);
  if(savedIndex>=0)customData.countries[svc.id][savedIndex]=market;else customData.countries[svc.id].push(market);
  const existing=svc.countries.find(c=>c.c.toLowerCase()===name.toLowerCase()&&c.cur===cur);if(existing)Object.assign(existing,market,{p:{...existing.p,...p}});else svc.countries.push(market);
  dedupeServiceMarkets(svc);persistCustom();closeModal('moCountry');renderApp();toast(`${name} pricing saved on this device.`);
}

// ── EVENTS AND LIVE EXCHANGE RATES ───────────────────────────────────────

const FX_CACHE_KEY='global-subscription-index-live-fx-v1';
const FX_REFRESH_MS=30*60*1000;
let fxRefreshPromise=null,lastFxRefresh=0;

function fxProviderTime(data){
  if(Number(data.time_last_update_unix))return new Date(Number(data.time_last_update_unix)*1000);
  if(Number(data.time_last_updated))return new Date(Number(data.time_last_updated)*1000);
  if(data.date)return new Date(`${data.date}T12:00:00Z`);
  throw new Error('FX provider timestamp missing');
}
function fxStamp(date){
  const today=new Date(),same=date.toDateString()===today.toDateString();
  return same?date.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):date.toLocaleDateString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
}
function applyFxRates(rates,source='Live provider FX'){
  Object.entries(rates).forEach(([currency,rate])=>{if(currency!=='USD'&&Number.isFinite(Number(rate))&&Number(rate)>0){FX[currency]=1/Number(rate);FX_STATUS[currency]=source;}});
}
async function requestFx(provider){
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),7000);
  try{
    const joiner=provider.url.includes('?')?'&':'?';
    const response=await fetch(`${provider.url}${joiner}refresh=${Date.now()}`,{signal:controller.signal,cache:'no-store',headers:{accept:'application/json'}});
    if(!response.ok)throw new Error(`FX HTTP ${response.status}`);
    const data=await response.json();
    if(!data.rates||provider.validate&&!provider.validate(data))throw new Error('Invalid FX response');
    const updated=fxProviderTime(data);
    if(!Number.isFinite(updated.getTime())||updated.getTime()>Date.now()+5*60*1000||Date.now()-updated.getTime()>72*60*60*1000)throw new Error('Stale FX response');
    return {rates:data.rates,updated,provider:provider.name};
  }finally{clearTimeout(timer)}
}
async function fetchLiveFX(manual=false){
  if(fxRefreshPromise)return fxRefreshPromise;
  const badge=$('fx-badge');
  badge.disabled=true;badge.classList.remove('fx-live');badge.innerHTML='<span class="status-dot"></span><span>Refreshing FX</span><span class="fx-time">…</span>';
  fxRefreshPromise=(async()=>{
    const providers=[
      {name:'ExchangeRate-API',url:'https://open.er-api.com/v6/latest/USD',validate:data=>data.result==='success'&&data.base_code==='USD'},
      {name:'ExchangeRate-API fallback',url:'https://api.exchangerate-api.com/v4/latest/USD',validate:data=>data.base==='USD'}
    ];
    let live=null;
    for(const provider of providers){try{live=await requestFx(provider);break}catch(error){}}
    if(live){
      applyFxRates(live.rates);lastFxRefresh=Date.now();
      try{localStorage.setItem(FX_CACHE_KEY,JSON.stringify({rates:live.rates,updated:live.updated.toISOString(),saved:lastFxRefresh,provider:live.provider}))}catch(error){}
      badge.classList.add('fx-live');badge.innerHTML=`<span class="status-dot"></span><span>Live FX</span><span class="fx-time">${fxStamp(live.updated)}</span>`;
      badge.title=`Live rates from ${live.provider}. Provider updated ${live.updated.toLocaleString()}. Click to refresh.`;
      renderMetrics();renderResults();if(manual)toast('Live exchange rates refreshed.');return;
    }
    let cached=null;
    try{cached=JSON.parse(localStorage.getItem(FX_CACHE_KEY)||'null')}catch(error){}
    if(cached?.rates&&cached.updated&&Number.isFinite(new Date(cached.updated).getTime())&&new Date(cached.updated).getTime()<=Date.now()+5*60*1000&&Date.now()-new Date(cached.updated).getTime()<72*60*60*1000){
      const updated=new Date(cached.updated);applyFxRates(cached.rates,'Cached provider FX');lastFxRefresh=Number(cached.saved)||0;
      badge.innerHTML=`<span class="status-dot"></span><span>Cached FX</span><span class="fx-time">${fxStamp(updated)}</span>`;
      badge.title=`Using the last successful live rates from ${updated.toLocaleString()}. Click to retry.`;renderMetrics();renderResults();return;
    }
    Object.keys(FX).forEach(c=>delete FX[c]);Object.assign(FX,BUNDLED_FX);Object.keys(FX_STATUS).forEach(c=>delete FX_STATUS[c]);Object.keys(FX).forEach(c=>FX_STATUS[c]=c==='USD'?'USD base':'Bundled FX; date unverified');renderMetrics();renderResults();
    badge.innerHTML='<span class="status-dot"></span><span>Snapshot FX</span><span class="fx-time">offline</span>';
    badge.title='Live exchange-rate providers are unavailable. Built-in snapshot rates are in use. Click to retry.';
    if(manual)toast('Live FX is unavailable; snapshot rates remain in use.');
  })();
  try{await fxRefreshPromise}finally{fxRefreshPromise=null;badge.disabled=false}
}


loadCountries().then(() => refreshCatalog()).then(() => {
  fetchLiveFX();
  setInterval(() => fetchLiveFX(), FX_REFRESH_MS);
  setInterval(() => refreshCatalog(), CATALOG_REFRESH_MS);
  window.addEventListener("online", () => { fetchLiveFX(true); refreshCatalog(true); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      if (Date.now() - lastFxRefresh > FX_REFRESH_MS) fetchLiveFX();
      refreshCatalog();
    }
  });
});
