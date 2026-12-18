# RepoPilot managed inference project evidence

This worksheet records evidence only. It cannot grant approval, enable inference or change a budget. Fill a private copy outside Git, then share only the redacted answers. Leave unavailable values as `unknown`. A missing price is never a zero price. Provide the observation time and a redacted source reference for each section. If an item is unavailable on the dashboard, use a project-specific record from the billing administrator or written provider confirmation.

Do not include API keys, raw organization or project IDs, authentication headers, cookies, account emails, payment details, invoices, unredacted screenshots, repository content or credentials. A short local alias is sufficient for discussion. Before execution, a trusted local check must match the actual organization and project to the approved evidence. An alias alone cannot establish that match.

## 1. Project and permissions

Use [Projects](https://platform.openai.com/settings/organization/projects) and the selected project's Limits and model permissions.

| Field | Redacted answer |
|---|---|
| Organization alias / project alias | unknown |
| Dedicated RepoPilot project created and active | unknown |
| Project owner or billing reviewer role, no personal name | unknown |
| Region, endpoint and data residency rules | unknown |
| API usage tier and service tier | unknown |
| Model access for `gpt-5.6-terra` | unknown |
| Responses generation permission | unknown |
| Responses input-count permission | unknown |
| Requests and tokens per minute available | unknown |
| Project and organization spend controls, amounts, resets, enforcement lag | unknown |
| Key-level limit available and configured, without key details | unknown |
| Remaining permitted spend sufficient for the proposed ceiling, yes or no | unknown |
| Checked at UTC / redacted evidence reference | unknown |

## 2. Billing terms

Use [Billing](https://platform.openai.com/settings/organization/billing/overview), the applicable project agreement and any written price confirmation. Public references include the [model card](https://developers.openai.com/api/docs/models/gpt-5.6-terra) and [pricing guide](https://developers.openai.com/api/docs/pricing). Supply numeric rates in USD per million tokens unless specified otherwise.

| Field | Redacted answer |
|---|---|
| Billing active and permitted for this project | unknown |
| Rate card version, effective date and expiry | unknown |
| Uncached input rate | unknown |
| Cached input rate | unknown |
| 30-minute cache-write rate or multiplier | unknown |
| Output rate and treatment of reasoning tokens | unknown |
| Long-context threshold and multipliers | unknown |
| Regional, tier, tax, currency, per-request, minimum or other charges and how they stack | unknown |
| Maximum total generation charge per case including all applicable premiums in USD | unknown |
| Checked at UTC / redacted evidence reference | unknown |

## 3. Separate input-count disclosure and fees

The [token-counting guide](https://developers.openai.com/api/docs/guides/token-counting) describes a separate POST. A price for generation does not establish a price for counting.

| Field | Redacted answer |
|---|---|
| Written fee terms for `POST /v1/responses/input_tokens` | unknown |
| Basis, including minimums, failed, interrupted and over-limit requests | unknown |
| Maximum all-in USD charge per count, covering the entire possible submitted request | unknown |
| Whether count includes schema, role framing, instructions and low reasoning setting | unknown |
| Documented upper bound on extra billed generation input vs count, in tokens | unknown |
| Count and generation model/version stability guarantee | unknown |
| How to verify final counts, actual charges and any unresolved sends | unknown |
| Checked at UTC / redacted evidence reference | unknown |

## 4. Privacy and decision

Check the project's contract against [API data controls](https://developers.openai.com/api/docs/guides/your-data) and [prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching). Do not infer either endpoint's terms from the other.

| Field | Redacted answer |
|---|---|
| Generation storage, abuse-monitoring and cache retention | unknown |
| Counting storage, abuse-monitoring and retention | unknown |
| Training opt-in, regional restrictions, ZDR or modified monitoring status | unknown |
| Synthetic-only disclosure allowed by project policy | unknown |
| Checked at UTC / redacted evidence reference | unknown |

**No spending authority.** USD 0.20 remains a proposal for the entire three-case batch. Neither completing this record nor approving a project lookup approves counting or generation. The first case would be `exact_function`. Review the exact private request, count and generation charges, and output before authorizing either remaining case. Keep all sends disabled while any mandatory evidence is unknown.
