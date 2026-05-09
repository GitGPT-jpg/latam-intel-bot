# WhatsApp Business API Setup Guide

This guide walks you through setting up Meta WhatsApp Business API (Cloud API) — the service this bot uses to send and receive WhatsApp messages.

> This uses the **Cloud API** (hosted by Meta), not the on-premise version. No additional infrastructure required beyond your own server for the webhook.

---

## Prerequisites

- A Facebook/Meta account
- A phone number **not already registered on WhatsApp** (can be a virtual/VoIP number)
- A publicly accessible **HTTPS** webhook URL (your server or a tunnel — see main README)

---

## Step 1: Create a Meta Business Account

1. Go to [business.facebook.com](https://business.facebook.com)
2. Click **Create Account** and follow the setup wizard
3. Note your **Business Manager ID** (visible in the URL)

---

## Step 2: Create a Meta Developer App

1. Go to [developers.facebook.com](https://developers.facebook.com)
2. Click **My Apps** → **Create App**
3. Select **Business** as the app type
4. Link it to the Business account from Step 1

---

## Step 3: Add WhatsApp to Your App

1. In your app dashboard, click **Add Product** → **WhatsApp** → **Set Up**
2. You'll be prompted to create or link a **WhatsApp Business Account (WABA)**
3. In **WhatsApp → API Setup**, note down:
   - **Phone Number ID** → set as `WHATSAPP_PHONE_NUMBER_ID` in `.env`
   - **WhatsApp Business Account ID** → set as `WHATSAPP_BUSINESS_ACCOUNT_ID` in `.env`

---

## Step 4: Get an Access Token

### Temporary Token (for testing)

On the **WhatsApp → API Setup** page, there's a temporary Access Token valid for 24 hours.
Copy it → set as `WHATSAPP_ACCESS_TOKEN` in `.env`.

### Permanent Token (for production)

1. Go to **Meta Business Settings** → **System Users**
2. Create a System User (Employee role)
3. Click **Add Assets** → select your WhatsApp app → grant `whatsapp_business_messaging` permission
4. Click **Generate Token** → set expiration to **Never**
5. Copy the generated token → `WHATSAPP_ACCESS_TOKEN` in `.env`

---

## Step 5: Configure Your Webhook

1. In **WhatsApp → Configuration**, set:
   - **Callback URL**: `https://your-domain.com/webhook`
   - **Verify Token**: same string you put in `WHATSAPP_VERIFY_TOKEN` in `.env`
2. Click **Verify and Save**
3. Under **Webhook fields**, subscribe to **messages**

The FastAPI app handles `GET /webhook` for the verification challenge automatically.

---

## Step 6: Add Test Recipient Numbers

In development mode, you can only send to allowlisted numbers:

1. In **WhatsApp → API Setup**, scroll to **To** field
2. Click **Manage phone number list** → add numbers (each receives an OTP to verify)
3. Set `TARGET_PHONE_NUMBERS` in `.env` to these numbers (no `+`, e.g. `8613800138000`)

---

## Step 7: Create and Submit a Message Template

WhatsApp Business API requires **approved message templates** for outbound messages initiated by your business (outside the 24h reply window).

### Template structure used by this bot

- **Name**: `latam_daily_brief` (configurable in `config.py`)
- **Category**: UTILITY
- **Variables**: `{{1}}` = date, `{{2}}` = summary text
- **Example body**:

```
📰 *Daily LatAm Brief — {{1}}*

{{2}}

Reply with any message to chat with the AI assistant.
```

### Option A: Submit via the utility script

```bash
python submit_template.py
```

Edit the template name/body at the top of `submit_template.py` to match your language and use case, then run the script.

### Option B: Submit via Meta Business Manager

1. Go to [business.facebook.com](https://business.facebook.com) → **WhatsApp Manager** → **Message Templates**
2. Click **Create Template**
3. Set Category, Name, Language, and Body with `{{1}}`, `{{2}}` variables
4. Submit for review

Templates in the **Utility** category are typically approved within minutes.

After approval, update `WHATSAPP_TEMPLATE_NAME` in `config.py` if you used a different name.

---

## Step 8: Go Live (Optional)

By default your app is in **Development mode** — you can only message allowlisted numbers.

To message any number:
1. Complete **Business Verification** in Meta Business Manager (requires company documents)
2. Request **Advanced Access** for `whatsapp_business_messaging`
3. Once approved, you can message any user who opts in

For personal/internal use (messaging only yourself or your team), development mode works indefinitely.

---

## Useful Resources

- [WhatsApp Cloud API — Getting Started](https://developers.facebook.com/docs/whatsapp/cloud-api/get-started)
- [Message Templates guide](https://developers.facebook.com/docs/whatsapp/business-management-api/message-templates)
- [Webhooks setup](https://developers.facebook.com/docs/whatsapp/cloud-api/guides/set-up-webhooks)
- [System Users](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/system-users)
- [Graph API Explorer](https://developers.facebook.com/tools/explorer/) — useful for testing API calls
