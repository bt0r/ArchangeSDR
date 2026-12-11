# Cerbera — Full Analysis

## 1. What is Cerbera?

**Cerbera** is a product by the company **Bastion** (security company). Its full name is "Bastion AI Proxy", and on macOS its service is called `tech.bastion.aiproxy` and its application is `/Applications/Bastion-AIProxy.app`.

Its tagline: **"The Security Platform for the Agent Era"**. Its purpose is to secure all AI traffic — browser LLMs, desktop apps, coding agents and CLIs, and MCP servers — through a transparent proxy.

It is installed via your MDM (Jamf, Intune, FleetDM, etc.) or via a downloadable package.

---

## 2. How does it work? (DPI or MITM?)

**Cerbera is both MITM (Man-in-the-Middle) AND selective DPI, but not for all traffic.**

### 2.1. MITM — YES (TLS Interception)

Cerbera installs a **local transparent proxy** on your machine. It behaves like a VPN client, but instead of routing your traffic to an internal network, it routes traffic destined for AI applications through a local inspection step before the request reaches the provider.

**TLS Interception (MITM)**:
- AI traffic is encrypted (HTTPS), so its proxy performs **HTTPS interception (TLS offloading)** to inspect it.
- A certificate is installed automatically via your MDM into the device's trust store.
- **Decryption happens locally on your machine** (not a cloud gateway). The plaintext exists only in memory on your own machine, for the moment a request is evaluated against rules, and is never written to disk or sent to Cerbera unless logging is explicitly enabled.

### 2.2. NOT full DPI — Selective

Cerbera **does not decrypt everything**. It only intercepts traffic to the AI endpoints it recognizes, and leaves all other traffic untouched.

> A request to a bank, a health portal, or personal webmail is never decrypted, never inspected, and never logged. It passes straight through.

This is the "do not decrypt" principle that mature secure web gateways apply to sensitive categories, except Cerbera **inverts the default**: instead of decrypting all traffic and carving out exceptions for sensitive sites, **it decrypts only the narrow set of AI endpoints** in its catalog and exempts everything else by default.

### 2.3. Protocol Support

| Protocol | Status | Notes |
|---|---|---|
| **HTTP/1.1** | ✅ Inspected | The baseline. Fully parsed, so all rules apply. |
| **HTTP/2** | ✅ Inspected | Negotiated over TLS via ALPN. |
| **HTTP/3 & QUIC** | ↪️ Passthrough | QUIC runs over UDP and is not decrypted today. It is passed through so traffic keeps working, but no rule is applied to it. |
| **WebSockets** | ✅ Inspected | Inspected after the HTTP upgrade, including over HTTP/2. |
| **Pinned apps** | ❌ Breaks | An app that trusts a specific certificate issuer rejects Cerbera's certificate. The fix is to pass the host through. |

### 2.4. Rule Evaluation

Rule evaluation is **signature-based (regex and binary logic)** not a local model. Therefore it adds negligible overhead next to the round trip to an AI provider, which itself typically takes seconds.

---

## 3. Capabilities

| Surface | What it does |
|---|---|
| **Browser LLMs** | Stops data leaks to ChatGPT, Claude and any web LLM. |
| **Desktop apps** | Inspects every prompt before it leaves the machine. Blocks unapproved apps. |
| **Agents & CLIs** | Cursor, Claude Code and every agent are held to your policy (no SSH keys, no production, no repositories). |
| **MCP servers** | Risk-sscores and detects rogue MCP servers before they connect. Blocks unverified servers. |
| **Redaction** | Strips secrets, source code and PII from a request before it leaves the machine. |
| **Shadow AI discovery** | In inventories every AI tool, model, agent and MCP server in use across your fleet (monitor-only mode). |
| **Personal accounts** | Detects non-enterprise account usage and requires enterprise accounts. |
| **Audit evidence** | Exports alerts and rule matches in OpenTelemetry format to your SIEM (SOC 2, ISO 27001). |

---

## 4. Privacy — What is collected?

- **Default**: only metrics (e.g. that a user used Claude). No prompt body, no response.
- **Never captured**: prompt bodies and AI responses (unless logging is explicitly enabled), non-AI traffic (banking, health, webmail), keystrokes, passwords and form inputs.
- **Logging body**: requires **two settings** to agree (organization-wide + per-rule).
- **Read sensitive data**: requires a **data request** with a reason, and it is time-boxed (30 minutes) and logged in an audit trail.

---

## 5. How to bypass this security?

Here are the methods, from the most invasive to the easiest:

### 5.1. Via MDM — Uninstall in one click

Cerbera can be **uninstalled in one click** through your MDM, which removes interception immediately. This is the method your IT will use when a user reports a conflict or problem.

### 5.2. Local uninstall (if installed manually, not MDM)

```bash
sudo /Applications/Bastion-AIProxy.app/Contents/Resources/uninstall.sh
```

That removes the proxy settings and untrusts the Cerbera certificate. **Reboot** afterwards so applications that are already running drop the old proxy settings.

### 5.3. Network Extension not approved (macOS)

macOS prompts the user to approve the network extension of Cerbera on first launch. **If it is not approved, the agent cannot intercept your traffic.** Approve it, or pre-approve it via an MDM configuration profile so users never see the prompt.

### 5.4. Certificate not trusted

If a client does not trust the certificate, it refuses the connection. If your MDM did not deploy the certificate profile, AI traffic will not be intercepted.

### 5.5. Pass through a specific host

For applications that do **certificate pinning** (e.g. an app that trusts a specific issuer not the device trust store), the resolution is to **pass the host through without decrypting**:

> When you pass a host through, Cerbera no longer monitors, redacts, or blocks its traffic — it only sees that a connection was made. This is the right trade-off for pinned apps and for sensitive destinations (banking, health) you deliberately choose not to inspect.

### 5.6. Stop the agent

```bash
# View its status
sudo launchctl list | grep tech.bastion.aiproxy

# Restart the agent (not stop)
sudo launchctl kickstart -k system/tech.bastion.aiproxy
```

To stop completely, run:
```bash
sudo launchctl stop system/tech.bastion.aiproxy
```

### 5.7. Remove your MDM profile

Remove the MDM profile that:
- Installs the package (Bastion-AIProxy)
- Deploys the certificate of trust
- Configures the proxy settings

---

## 6. Summary

| Question | Answer |
|---|---|
| **Is it Deep Packet Inspection?** | **No**, not full DPI. It is MITM **selective**: decrypts only AI endpoints it recognizes (HTTP/1.1, HTTP/2, WebSockets). All other traffic (banking, health, webmail) is not decrypted and not inspected. |
| **Is it Man-in-the-Middle?** | **Yes**, for known AI traffic. It performs TLS interception with a per-device certificate installed via MDM. |
| **What are its capabilities?** | Browser LLMs, Desktop apps, Agents/CLIs, MCP servers, Redaction, Shadow AI discovery, Audit evidence. |
| **Is it to analyze all web traffic?** | **Only AI traffic**. It does not analyze general web browsing. It analyzes ChatGPT, Claude, Cursor, Claude Code, MCP servers. |
| **How to bypass?** | MDM uninstall (1 click), local uninstall script, don't approve network extension, pass through host, stop agent via launchctl. |

---

## 7. Recommendation for your bypass

**The easiest and safest method** depends on how you installed it:

1. **If installed via MDM** (your case): contact your IT and request an uninstall (it can be done in one click). That is the documented and supported method.
2. **If installed manually**: run `sudo /Applications/Bastion-AIProxy.app/Contents/Resources/uninstall.sh` and reboot.
3. **To bypass a specific app** (e.g. an app that does pinning): request a pass through for that host to your IT.

**Note**: Bypassing this security is your choice. If your IT installed Cerbera for compliance (SOC 2, ISO 27001), bypassing it removes your exposure and audit trail. Ask your IT first, see if they want you to bypass and for who.