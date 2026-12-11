class BleAreaPanel extends HTMLElement {
  constructor() {
    super();
    this._iframe = null;
    this._lastToken = null;
    this._lastLang = null;
    this._onMessage = this._onMessage.bind(this);
  }

  set hass(hass) {
    this._hass = hass;
    this._pushToken();
  }

  set narrow(_v) {}
  set route(_v) {}
  set panel(_v) {}

  connectedCallback() {
    window.addEventListener("message", this._onMessage);
    if (this._iframe) {
      this._lastToken = null;
      this._pushToken(true);
      return;
    }
    this.style.display = "flex";
    this.style.flexDirection = "column";
    this.style.flex = "1 1 auto";
    this.style.width = "100%";
    this.style.height = "100%";
    this.style.minHeight = "calc(100vh - var(--header-height, 56px))";

    const iframe = document.createElement("iframe");
    iframe.src = "/ble_area_detection/index.html";
    iframe.title = "BLE Area Detection";
    iframe.addEventListener("load", () => this._pushToken(true));
    iframe.style.border = "0";
    iframe.style.width = "100%";
    iframe.style.height = "100%";
    iframe.style.flex = "1 1 auto";
    iframe.style.minHeight = "0";
    iframe.style.display = "block";
    this._iframe = iframe;
    this.appendChild(iframe);
  }

  disconnectedCallback() {
    window.removeEventListener("message", this._onMessage);
  }

  _onMessage(event) {
    if (event.origin !== window.location.origin) return;
    if (!this._iframe || event.source !== this._iframe.contentWindow) return;
    if (event.data === "ble-area-ready") {
      this._pushToken(true);
    }
  }

  _pushToken(force = false) {
    if (!this._iframe || !this._iframe.contentWindow) return;
    const auth = this._hass && this._hass.auth;
    const token = (auth && auth.data && auth.data.access_token) || (auth && auth.accessToken) || null;
    const language = (this._hass && (this._hass.language || (this._hass.locale && this._hass.locale.language))) || navigator.language || "en";
    if (!token) return;
    if (!force && token === this._lastToken && language === this._lastLang) return;
    this._lastToken = token;
    this._lastLang = language;
    this._iframe.contentWindow.postMessage({ type: "ble-area-auth", token, language }, window.location.origin);
  }
}

customElements.define("ble-area-panel", BleAreaPanel);
