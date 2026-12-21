---
name: whatsapp
description: Send a WhatsApp message to a contact or number. Use for any WhatsApp send.
---

Call `whatsapp_send {contact, text}` or `{phone: "+91...", text}` (skips lookup). The gateway resolves a number, opens that exact chat by deep link with the text typed, and taps send by resource id.

- ok:true: STOP and report sent. Do not verify on screen.
- ambiguous:true: ask with `operator_ask_user` for the exact name or number, call again.
- needs_permission: call `phone.request_contacts_permission`; tell him to allow it once.
- ok:false "sitting unsent": the text is typed but the send tap failed. Say exactly that.
- Unknown contact or sensitive content: confirm once with `operator_ask_user` (exact recipient and text).
- Never hand-drive WhatsApp sends. If you ever must type into a chat, `phone.describe_screen` first and confirm the header is exactly the recipient; otherwise `phone.back`. A wrong recipient is the worst failure.
