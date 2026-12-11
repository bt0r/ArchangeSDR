# Cerbera — Analysis complet

## 1. Que es Cerbera?

**Cerbera** es un produit de l'entrepris **Bastion** (security company). Son nom complet es « Bastion AI Proxy », et sur macOS son service se l'apelle `tech.bastion.aiproxy` et son application es `/Applications/Bastion-AIProxy.app`.

Son slogan: **« The Security Platform for the Agent Era »**. Son mir es de sécurize toutt traffic AI — navigatge LLMs, application desktop, agents de CLI, et serveur MCP — via un transparent proxy.

Il est installato via ton MDM (Jamf, Intune, FleetDM, etc.) ou via un package downloadable.

---

## 2. Comment elle fonctione? (DPI ou MITM?)

**Cerbera est both MITM (Man-in-the-Middle) EEL DPI selective, ma pas pour toutt traffic.**

### 2.1. MITM — OUI (TLS Interception)

Cerbera install un **local transparent proxy** sur ton machine. Il se comport comme un client VPN, ma au lieu de route ton traffic vers un reseau entern, il route ton traffic destina vers application AI vers un inspection local avant que la request arrive vers son provider.

**TLS Interception (MITM)**:
- L'AI traffic es cripted (HTTPS), alora son proxy fait **HTTPS interception (TLS offloading)** pour l'inspecton.
- Un certificiate es installado automaticament via ton MDM vers son trust store de ton device.
- **La decryption fait localament sur ton machine** (pas un cloud gateway). Son plaintext existe sol en la mémoire sur ton propre machine, pour son moment un request es evaluate vers les rules, et il es jamais escript vers disco ni envoy vers Cerbera (que un rule logging es explicitamente enable).

### 2.2. Pas DPI complet — Selective

Cerbera **no decrypte toutt**. Il es only intercept ton traffic vers les AI endpoints que il recognize, e il laiss toutt autre traffic untouched.

> Un request vers une banque, un portal de santé, ou un webmail personal es jamas decrypt, jamas inspect, e jamas log. Il pass toutt drèt.

C'est le « do not decrypt » printique que les mature secure web gateways appliquent vers les sensitive categories, ma Cerbera **invert le default**: au lieu de decrypt toutt traffic e carve out exceptions vers les sensitive sites, **il decrypt sol le ensemble set d'AI endpoints** en son catalog e exem toutt autre de default.

### 2.3. Protocol Support

| Protocol | Status | Notes |
|---|---|---|
| **HTTP/1.1** | ✅ Inspected | La baseline. Tout parsed, donc all rules applient. |
| **HTTP/2** | ✅ Inspected | Negotiate sur TLS via ALPN. |
| **HTTP/3 & QUIC** | ↪️ Passthrough | QUIC tourne sur UDP e es pas decrypte today. Il pass tout drèt, ma no rule est applient. |
| **WebSockets** | ✅ Inspected | Inspect après l'HTTP upgrade, inclive sur HTTP/2. |
| **Pinned apps** | ❌ Rompe | Un app qui trust un specific certificate issuer reject le certificiate de Cerbera. La fix es de pass son host drèt. |

### 2.4. Rule Evaluation

La rule evaluation es **signature-based (regex e binary logic)** pas un local model. Therefore il ajout negable overhead drèt le round trip vers un AI provider, qui itesimend typically seconds.

---

## 3. Capabilities (capacities)

| Surface | What it does |
|---|---|
| **Browser LLMs** | Bloque l'fèr de données vers ChatGPT, Claude et tout web LLM. |
| **Desktop apps** | Inspect tout prompt avant que il sort de ton machine. Block application non-approbved. |
| **Agents & CLIs** | Cursor, Claude Code et tout agent are hold vers ton policy (no SSH keys, no production, no repositories). |
| **MCP servers** | Risk-score et detect rogue MCP servers avant que ils connect. Block servers non-verified. |
| **Redaction** | Strip secrets, source code e PII d'una request avant que sort de ton machine. |
| **Shadow AI discovery** | Invent tout AI tool, model, agent e MCP server en use vers ton fleet (monitor-only mode). |
| **Personal accounts** | Detect non-enterprise account usage e require enterprise accounts. |
| **Audit evidence** | Export alerts e rule matches en format OpenTelemetry pour ton SIEM (SOC 2, ISO 27001). |

---

## 4. Privacy — Que es collectay?

- **Default**: sol metrics (p. ex. que un user a used Claude). Pas prompt body, pas response.
- **Jamas capture**: prompt bodies e AI responses (sol sur logging es explicitamente enable), non-AI traffic (banking, health, webmail), keystrokes, passwords e form inputs.
- **Logging body**: requires **dees settings** de agree (organization-wide + per-rule).
- **Read sensitive data**: requires un **data request** avec un reason, e es time-boxed (30 minutes) e logged en audit trail.

---

## 5. Comment bypass cette sécurité?

Ci sont les methods, du de la plus invasives à la plus drée:

### 5.1. Via MDM — Uninstall in un click

Cerbera pees pees **uninstall in un click** through ton MDM, que removes interception immediate. This es la method que il IT eel use quand un user report un conflict o problem.

### 5.2. Uninstall local (si installato ma manual, pas MDM)

```bash
sudo /Applications/Bastion-AIProxy.app/Contents/Resources/uninstall.sh
```

Que removes son proxy settings e sort untrust le Cerbera certificate. **Reboot** après pour que les applications qui tournd déjun drop les old proxy settings.

### 5.3. Network Extension non-approbved (macOS)

macOS demand que l'utilisateur approb un le network extension de Cerbera au son first launch. **Untant il es approbved, son agent ees pas intercept ton traffic.** Approb it, ou pre-approb it via un MDM configuration profile pour que les users jamay see un prompt.

### 5.4. Certificiate non-trust

Si un client pas trust son certificiate, il refuse la connection. Si ton MDM pas deploy son profil certificiate, l'AI traffic ees pas intercept.

### 5.5. Pass through un specific host

Pour les application qui font **certificate pinning** (p. ex. un app qui trust un specific issuer pas son device trust store), la resolution es de **pass son host drèt sans decrypt**:

> When you pass a host drèt, Cerbera no longeer monitor, redact, o block son traffic — il sol sees que un connection es fait. This es son right trade-off pour pinned apps e pour sensitive destinations (banking, health) que tu deliberate choose pas inspect.

### 5.6. Stopper l'agent

```bash
# Veir son status
sudo launchctl list | grep tech.bastion.aiproxy

# Restart l'agent (pas stop)
sudo launchctl kickstart -k system/tech.bastion.aiproxy
```

Pour stop completely, tu peers:
```bash
sudo launchctl stop system/tech.bastion.aiproxy
```

### 5.7. Remove ton MDM profile

Remove un le profil MDM qui:
- Es installate son package (Bastion-AIProxy)
- Es deploy son certificat de trust
- Es configure son proxy settings

---

## 6. Summary

| Question | Réponse |
|---|---|
| **Es C'est du Deep Packet Inspection?** | **No**, pas DPI complet. Es MITM **selective**: decrypt sol les AI endpoints que il recognize (HTTP/1.1, HTTP/2, WebSockets). Tout autre traffic (banking, health, webmail) es pas decrypt e pas inspect. |
| **Es C'est du Man-in-the-Middle?** | **Oui**, pour ton traffic AI known. It fait TLS interception avec un certificiate per-device installado via MDM. |
| **Queles son capabilities?** | Browser LLMs, Desktop apps, Agents/CLIs, MCP servers, Redaction, Shadow AI discovery, Audit evidence. |
| **Es C'est pour analyze ton traffic web?** | **Sol pour AI traffic**. Il pas analyze ton navigage web generical. Il analyse ChatGPT, Claude, Cursor, Claude Code, MCP servers. |
| **Comment bypass?** | MDM uninstall (1 click), local uninstall script, pas approb network extension, pass through host, stop agent via launchctl. |

---

## 7. Recommendation pour ton bypass

**La method plus drée e plus safe** deped de comment ton installato:

1. **Si installato via MDM** (ton cas): contact ton IT e demand un uninstall (il pees fit un click). Il es son method文档ated e support.
2. **Si installato ma manual**: run `sudo /Applications/Bastion-AIProxy.app/Contents/Resources/uninstall.sh` e reboot.
3. **Pour bypass un app specific** (p. ex. un app qui fait pinning): demand un pass through pour son host vers ton IT.

**Note**: Bypass cette security ees son son choice. Si ton IT ees installate Cerbera pour compliance (SOC 2, ISO 27001), bypass it poot ton exposure e audit trail. Es toask to ton IT avant de bypass, ees ils ees want tu bypass e pour qui.