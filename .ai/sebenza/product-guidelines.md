# Product Guidelines

## Scope

This repository is a public, AGPL-3.0 developer tool — not a healthcare product or a marketing
surface. Ground Truth Systems brand standards govern **how we write**: voice, style, and terminology.
They do **not** import the corporate tagline, the healthcare value propositions, or the
Foundation/Core/Agents architecture narrative. Do not put the tagline in the README.

## Voice

| Attribute | How it applies here |
|---|---|
| **Authoritative** | State how the plugin behaves as fact. No hedging about whether tokens refresh — document exactly when they do. |
| **Trustworthy** | Foreground verification and accountability: what is logged, what is redacted, what happens on failure. Never overstate security properties. |
| **Technical yet accessible** | Assume competence with Python and OAuth, not familiarity with Hermes Agent internals. Define terms on first use. |
| **Forward-thinking** | *Deliberately de-emphasized.* This is infrastructure. Claim no vision; describe what works today. |

## Writing style

- Active voice, direct statements. "The plugin refreshes the token 60 seconds before expiry," not
  "tokens are refreshed."
- Lead with the benefit, follow with the feature — in the README opening only. In reference sections,
  lead with behaviour.
- Expand every acronym on first use per document.
- No marketing superlatives in technical documentation. No "seamless", "effortless", "blazing".
- Second person for instructions ("Set `HERMES_OAUTH_CLIENT_ID`"), third person for behaviour.

## Terminology

| Use | Not |
|---|---|
| Ground Truth Systems | GTS, Ground Truth, GT Systems |
| Hermes Agent | hermes, Hermes agent, Hermes-Agent |
| agentgateway | AgentGateway, Agent Gateway, agent-gateway |
| OAuth 2.0 | Oauth, oauth, OAUTH, OAuth2 |
| client-credentials grant | client credential flow, machine auth |
| access token | auth token, bearer, JWT (unless specifically a JWT) |
| identity provider (IdP) | auth server, OAuth server, SSO |
| model provider plugin | provider, driver, connector |
| OpenAI-compliant | OpenAI-like, ChatGPT-compatible |

## Error and log output

- **Never emit a secret or token.** Redact to a fixed mask; never log a prefix or suffix of a
  credential.
- Every error names what failed, why, and the single next action. Three parts, no more.
- **Fail at configuration time, not inference time.** Validate the token URL, client ID, and secret at
  load; a missing secret must not surface as a confusing `401` on the user's first message.
- Distinguish the two failure domains clearly — an IdP token-exchange failure and a model-endpoint
  failure must never produce the same message.

## Developer experience principles

1. **Invisible when working.** The success state is that an application engineer never learns this
   plugin exists.
2. **Configuration, never code.** Operators configure via environment variables and `config.yaml`. No
   one should edit Python to point at a different IdP.
3. **Secure by default.** No secret has a default value. No credential is written to a tracked file.
   Refusing to start beats starting insecurely.
4. **Copy-pasteable, obviously fake examples.** Placeholders use reserved example domains
   (`https://idp.example.com/oauth2/token`) so nothing is ever mistaken for a live endpoint.
5. **README order:** what it does → prerequisites → install → configure → verify it works →
   troubleshoot. Troubleshooting is a first-class section, not an appendix.

## Visual identity

Largely inapplicable — there is no UI. Where it does apply: monospace for all technical content;
Mermaid for diagrams in Markdown. If a diagram or badge carries colour, use the Electric Blue accent
on a dark background, maintaining high contrast.
