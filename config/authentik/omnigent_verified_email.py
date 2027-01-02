# authentik OAuth2 provider scope mapping, scope name "email". Assign ONLY to the Omnigent provider.
# Omnigent signs nobody in unless email_verified is true, and authentik's stock mapping says false.
# An address counts as verified only while it equals the marker an operator recorded on the user, so an
# account whose address is later changed stops being able to sign in. It grants no application access.
address = request.user.attributes.get("email_verified_address", "")
return {"email": request.user.email, "email_verified": bool(address) and address == request.user.email}
