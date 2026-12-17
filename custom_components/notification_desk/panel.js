/* Local Home Assistant panel. Only static markup is assigned as HTML. */
const template = document.createElement("template");
template.innerHTML = `
<style>
:host{--accent:var(--primary-color);--muted:var(--secondary-text-color);--line:var(--divider-color);--ha-sidebar-width:min(100vw,calc(500px + var(--safe-area-inset-left,0px)))}
@media(max-width:870px){:host{--ha-sidebar-width:100vw}}
*{box-sizing:border-box}
.frame{display:flex;flex-direction:column;height:100%;background:var(--primary-background-color);color:var(--primary-text-color);font-family:var(--ha-font-family-body,inherit);font-size:var(--ha-font-size-m,1rem);line-height:1.45}
header{display:flex;align-items:center;gap:var(--ha-space-2,8px);padding:var(--safe-area-inset-top,0px) var(--ha-space-4,16px) 0 calc(var(--safe-area-inset-left,0px) + 8px);min-height:calc(var(--header-height,56px) + var(--safe-area-inset-top,0px));font-size:var(--ha-font-size-xl,20px);font-weight:var(--ha-font-weight-medium,500);border-bottom:1px solid var(--line);background:var(--app-header-background-color,var(--card-background-color));color:var(--app-header-text-color,var(--primary-text-color))}
main{flex:1;overflow:auto;padding:0 calc(var(--safe-area-inset-right,0px) + 18px) var(--safe-area-inset-bottom,0px) calc(var(--safe-area-inset-left,0px) + 18px)}
:host(:dir(rtl)) #close svg{transform:rotate(180deg)}
button,select{font:inherit;font-size:14px;border:0;background:none;color:inherit;padding:8px;min-height:44px;border-radius:6px}
button,select,summary{cursor:pointer}
button:hover,select:hover,summary:hover{background:color-mix(in srgb,currentColor 5%,transparent)}
svg{display:block;width:24px;height:24px;fill:currentColor}
details{border-bottom:1px solid var(--line)}
summary{list-style:none;padding:15px 0}
summary::-webkit-details-marker{display:none}
.line{display:flex;align-items:baseline;gap:7px}
.subject{overflow-wrap:anywhere;white-space:pre-wrap}
.unread .subject{font-weight:600}
.shared{display:inline-block;vertical-align:-3px;width:19px;height:19px;color:var(--accent);margin-inline-end:6px}
time{margin-inline-start:auto;white-space:nowrap}
time,.info,.empty{color:var(--muted);font-size:13px}
.body{white-space:pre-wrap;overflow-wrap:anywhere;margin-top:2px}
.actions{display:flex;align-items:center;flex-wrap:wrap;padding-bottom:10px;color:var(--accent);gap:2px}
select{background:var(--card-background-color);color:var(--primary-text-color)}
.empty{padding:40px 0;text-align:center}
[role=alert]{color:var(--error-color)}
</style>
<ha-drawer type="modal"><div class="frame"><header><button id="close" aria-label="Close Notification Desk"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11H7.83l5.59-5.59L12 4l-8 8 8 8 1.42-1.41L7.83 13H20z"/></svg></button>Notification Desk</header>
<main><div role="alert"></div><section aria-label="Messages"></section></main></div></ha-drawer>`;

const shared = document.createElement("template");
shared.innerHTML = `<svg class="shared" viewBox="0 0 24 24" role="img" aria-label="Shared with household"><title>Shared with household</title><circle cx="9" cy="7" r="4"/><circle cx="17.5" cy="8" r="3"/><path d="M1 21v-2c0-4 4-6 8-6s8 2 8 6v2zm18 0v-2c0-2.5-1-4.3-3-5.7 4-.3 7 1.8 7 5.7v2z"/></svg>`;

function add(parent, tag, text, cls) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text != null) item.textContent = text;
  parent.append(item);
  return item;
}
function button(parent, label, fn) {
  const b = add(parent, "button", label);
  b.onclick = fn;
  return b;
}
const date = seconds => new Date(seconds * 1000).toLocaleString(undefined, {
  month:"short", day:"numeric", hour:"numeric", minute:"2-digit"
});

class DeskPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode:"open"}).append(template.content.cloneNode(true));
    this.find = selector => this.shadowRoot.querySelector(selector);
    this.openKey = null;
    this.version = 0;
    this.drawer=this.find("ha-drawer");
    this.drawer.accessibleLabel="Notification Desk";
    this.find("#close").onclick=()=>this.closeDialog();
    this.drawer.addEventListener("hass-drawer-closed",event=>{
      event.stopPropagation();
      this.finish();
    });
  }
  showDialog() {
    this.active=true;
    if (this.ha && this.isConnected) this.connect();
    requestAnimationFrame(()=>{
      if (!this.active) return;
      this.drawer.direction=getComputedStyle(this).direction;
      this.drawer.open=true;
    });
  }
  closeDialog() {
    if (this.drawer.open) this.drawer.open=false;
    else this.finish();
  }
  finish() {
    if (!this.active) return;
    this.active=false;
    this.disconnect();
    this.data=null;
    this.find("section").replaceChildren();
    this.dispatchEvent(new CustomEvent("dialog-closed", {detail:{dialog:this.localName},bubbles:true,composed:true}));
  }
  set hass(value) {
    const changed = this.ha?.connection !== value.connection || this.ha?.user?.id !== value.user?.id;
    this.ha = value;
    if (changed && this.isConnected && this.active) this.connect();
  }
  connectedCallback() { if (this.active && this.ha) this.connect(); }
  disconnectedCallback() { this.disconnect(); }
  disconnect() {
    this.version++;
    clearTimeout(this.timer);
    this.subscription?.then(unsubscribe => unsubscribe()).catch(()=>{});
    this.subscription = null;
  }
  connect() {
    this.disconnect();
    this.data = null;
    this.find("section").replaceChildren();
    this.openKey = null;
    this.find("section").textContent = "Loading messages…";
    this.subscription = this.ha.connection.subscribeEvents(() => {
      clearTimeout(this.timer);
      this.timer = setTimeout(()=>this.refresh(),100);
    },"notification_desk_changed");
    this.subscription.catch(()=>{this.find("[role=alert]").textContent="Live updates unavailable. Reload the page to refresh.";});
    this.refresh();
  }
  async service(service,service_data={}) {
    const result = await this.ha.callWS({type:"call_service",domain:"notification_desk",service,service_data,return_response:true});
    return result.response;
  }
  async refresh() {
    const generation=++this.version;
    try {
      const active = await this.service("get_pending",{include_snoozed:true});
      if (generation!==this.version) return;
      this.data = active.notifications.sort((a,b)=>b.created-a.created);
      this.find("[role=alert]").textContent="";
      this.render();
    } catch(e) {
      if (generation===this.version) this.find("[role=alert]").textContent=e.message||"Could not load inbox.";
    }
  }
  async act(op,params) {
    if (this.busy) return;
    this.busy=true;
    try { await this.service(op,params); this.openKey=null; await this.refresh(); }
    catch(e) { await this.refresh(); this.find("[role=alert]").textContent=e.message||"Could not save change."; }
    finally { this.busy=false; }
  }
  render() {
    if (!this.data) return;
    const list=this.find("section");
    list.replaceChildren();
    if (!this.data.length) add(list,"div","No messages.","empty");
    for (const r of this.data) {
      const key = r.notification_id + "/" + r.audience;
      const card=add(list,"details");
      card.name="messages";
      card.open=this.openKey===key;
      card.ontoggle=()=>{
        if (!card.isConnected) return;
        if (card.open) this.openKey=key;
        else if (this.openKey===key) this.openKey=null;
      };
      const summary=add(card,"summary",null,r.read?"":"unread");
      const line=add(summary,"div",null,"line");
      const subject=add(line,"span",null,"subject");
      if (r.audience==="household") subject.append(shared.content.cloneNode(true));
      subject.append(r.title || r.message);
      const created=new Date(r.created*1000);
      const today=created.toDateString()===new Date().toDateString();
      const time=add(line,"time",created.toLocaleString(undefined,today?
        {hour:"numeric",minute:"2-digit"}:{month:"short",day:"numeric"}));
      time.title=date(r.created);
      time.dateTime=created.toISOString();
      if (r.title) add(summary,"div",r.message,"body");
      if (r.wake) add(summary,"div",(r.status==="snoozed"?"Snoozed until ":"Reminder at ")+date(r.wake),"info");
      if (r.expires) add(card,"div","Expires "+date(r.expires),"info");
      for (const [index, attempt] of (r.deliveries || []).entries()) {
        const when = attempt.time ? " · " + date(attempt.time) : "";
        add(card,"div","Reminder "+(index+1)+when+" · "+attempt.outcome.replaceAll("_"," "),"info");
      }
      const params={notification_id:r.notification_id,audience:r.audience,revision:r.revision};
      const actions=add(card,"div",null,"actions");
      button(actions,"Acknowledge",()=>this.act("acknowledge",params));
      if (!r.read) button(actions,r.clear_on_read?"Read and clear":"Mark read",()=>this.act("read",params));
      if (r.status==="snoozed") button(actions,"Resume now",()=>this.act("resume",params));
      const select=add(actions,"select");
      select.setAttribute("aria-label","Snooze duration");
      for(const t of [5,10,15,30,60,120,240,1440]) add(select,"option",t+" min").value=t;
      select.value="10";
      button(actions,"Snooze",()=>this.act("snooze",{...params,duration:{minutes:Number(select.value)}}));
      button(actions,"Dismiss",()=>this.act("dismiss",params));
    }
  }
}

// The normal sidebar path uses HA's dialog manager so the underlying dashboard
// stays mounted. Direct URLs also work when the global module has just loaded.
class DeskRoute extends DeskPanel {
  connectedCallback() { this.showDialog(); }
  finish() {
    if (!this.active) return;
    this.active=false;
    this.disconnect();
    history.replaceState(null,"","/");
    window.dispatchEvent(new CustomEvent("location-changed",{detail:{replace:true}}));
  }
}

if (!customElements.get("notification-desk-drawer")) {
  customElements.define("notification-desk-drawer",DeskPanel);
  customElements.define("notification-desk-panel",DeskRoute);
  window.addEventListener("click",event=>{
    if (event.defaultPrevented || event.button!==0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey) return;
    const path=event.composedPath();
    const link=path.find(el=>el.id==="sidebar-panel-notification-desk");
    if (!link || !path.some(el=>el.localName==="ha-sidebar")) return;
    event.preventDefault();
    event.stopPropagation();
    link.dispatchEvent(new CustomEvent("show-dialog",{
      bubbles:true,composed:true,detail:{
        dialogTag:"notification-desk-drawer",
        dialogImport:async()=>{},dialogParams:{}
      }
    }));
  },true);
}
