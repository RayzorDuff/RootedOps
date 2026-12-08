"""Bind the native OrgWorks page to the session transport on the gateway."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit


def widget(name, kind, columns, rows, **properties):
    return dict(widgetName=name, widgetId=name, parentId="0", type=kind,
                leftColumn=columns[0], rightColumn=columns[1], topRow=rows[0], bottomRow=rows[1],
                parentColumnSpace=12, parentRowSpace=10, isVisible=True,
                dynamicBindingPathList=[], dynamicTriggerPathList=[], **properties)


def binding(target, name, expression, *, trigger=False):
    target[name] = "{{ " + expression + " }}"
    target["dynamicTriggerPathList" if trigger else "dynamicBindingPathList"].append({"key": name})


def bind_native(export, gateway_origin):
    origin = urlsplit(gateway_origin)
    if (origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.path or origin.query or origin.fragment):
        raise ValueError("Gateway must be an exact HTTPS origin")

    canvas = export["pageList"][0]["unpublishedPage"]["layouts"][0]["dsl"]
    widgets = {item["widgetName"]: item for item in canvas["children"]}
    origin_literal = json.dumps(gateway_origin)
    valid = f"GatewayTransport.messageMetadata?.origin === {origin_literal}"
    message = "GatewayTransport.message"
    current = f"({valid} && {message}?.state?.organization === Organization.selectedOptionValue)"
    state = f"({current} ? {message}.state : {{}})"
    request = f"{state}.request"
    organization = widgets["Organization"]
    organization.update(defaultOptionValue="dank", isFilterable=True,
                        dynamicPropertyPathList=[{"key": "sourceData"}])

    def command(operation, *, body="undefined", request_id="undefined"):
        return (
            "postWindowMessage({type:'orgworks-request', "
            f"operation:'{operation}', organization:Organization.selectedOptionValue, "
            f"body:{body}, requestId:{request_id}}}, 'GatewayTransport', {origin_literal})"
        )

    def button(name, label, columns, rows, operation, *, body="undefined",
               request_id="undefined", enabled="true"):
        item = widget(name, "BUTTON_WIDGET", columns, rows, text=label, buttonVariant="PRIMARY")
        binding(item, "onClick", command(operation, body=body, request_id=request_id), trigger=True)
        binding(item, "isDisabled", f"!({valid} && {message}?.status !== 401 && ({enabled}))")
        return item

    def label(name, rows, expression, *, overflow="NONE"):
        item = widget(name, "TEXT_WIDGET", (1, 63), rows, textAlign="LEFT", fontSize="1rem",
                      overflow=overflow)
        binding(item, "text", expression)
        return item

    def select(name, label_text, columns, rows, source):
        item = widget(name, "SELECT_WIDGET", columns, rows, labelText=label_text, labelPosition="Top",
                      optionLabel="label", optionValue="value", isFilterable=True,
                      placeholderText="Choose " + label_text.lower(),
                      dynamicPropertyPathList=[{"key": "sourceData"}])
        binding(item, "sourceData", source)
        return item

    transport = widget("GatewayTransport", "IFRAME_WIDGET", (0, 2), (111, 114),
                       title="OrgWorks session transport", source=gateway_origin + "/panel/native-transport")
    binding(transport, "onMessageReceived",
            f"{valid} && {message}?.operation === 'session' && {message}?.status === 200"
            f" ? {command('workspace')} : undefined", trigger=True)
    service_names = {
        "mailbox": "Mailbox", "mailbox_access": "Mailbox access",
        "collaboration": "Collaboration", "activation": "Activation",
        "identity": "Identity", "mailflow": "MailFlow", "contacts": "Contacts",
        "credential_scope": "Credential scope",
    }

    def service_widget(name):
        return "Service" + name.title().replace("_", "")

    reset = "".join(f"resetWidget('{service_widget(name)}'); " for name in service_names)
    binding(organization, "onOptionChange",
            "resetWidget('ConfirmOffboard'); " + reset + command("workspace"), trigger=True)
    controls = [
        label("SessionStatus", (1, 6),
              f"!({valid}) ? 'Connecting to OrgWorks' : "
              f"({message}?.operation === 'logout' || {message}?.status === 401) ? 'OrgWorks session ended' : "
              f"{message}?.status === 403 ? 'Organization access denied' : "
              f"{message}?.status >= 400 ? 'OrgWorks could not complete this operation' : "
              f"{message}?.refreshError ? (({{submit:'Request submitted', approve:'Request approved', "
              "acknowledge:'Checkpoint recorded', offboard:'Organization access revoked', "
              f"credential:'Credential action recorded'}}[{message}?.operation] || 'Operation recorded') "
              "+ '; refresh failed — use Refresh status') : "
              f"({{preview:'Dry run complete', people:'Members loaded', submit:'Request submitted', "
              "approve:'Request approved', status:'Status refreshed', acknowledge:'Checkpoint recorded', "
              "offboard:'Organization access revoked', "
              f"credential:'Credential action recorded'}}[{message}?.operation] || 'OrgWorks connected')"),
        organization,
        button("LoadWorkspace", "Load organization", (32, 48), (8, 13), "workspace"),
        button("Logout", "End OrgWorks session", (48, 63), (8, 13), "logout"),
        widgets["IndividualName"], widgets["MailboxAddress"],
    ]
    service_widgets = []
    for index, (name, title) in enumerate(service_names.items()):
        left = 1 + 16 * (index % 4)
        top = 23 + 4 * (index // 4)
        checkbox = widget(service_widget(name), "CHECKBOX_WIDGET", (left, min(left + 16, 63)),
                          (top, top + 4), label=title, defaultCheckedState=False)
        binding(checkbox, "isVisible", f"!!{state}.workspace?.services?.some(row => row.name === '{name}')")
        service_widgets.append(checkbox)
    selected = "[" + ",".join(
        f"{service_widget(name)}.isChecked ? '{name}' : null" for name in service_names
    ) + "].filter(Boolean)"
    people = select("ExistingPerson", "Existing member (optional)", (32, 48), (23, 30),
                    f"({state}.people?.people || []).map(x => ({{label:x.display_name,value:x.id}}))")
    service_dependencies = (
        "(() => { "
        f"const profile = {state}.workspace?.services || []; "
        f"const selected = new Set(({selected}).filter(name => profile.some(row => row.name === name))); "
        "for (const name of selected) for (const dependency of "
        "profile.find(row => row.name === name)?.prerequisites || []) selected.add(dependency); "
        "return [...selected]; })()"
    )
    intent = "{email:MailboxAddress.text,services:" + service_dependencies + "}"
    submission = ("{...(" + intent + "),display_name:IndividualName.text,"
                  "...(ExistingPerson.selectedOptionValue ? {existing_person:ExistingPerson.selectedOptionValue} : {})}")
    request_id = f"{request}?.id"
    ready_to_submit = f"{current} && !!{state}.workspace && ({selected}).length > 0"
    controls += [
        *service_widgets,
        label("WorkspaceStatus", (32, 36), f"{state}.workspace ? 'Organization workspace loaded' : ''"),
        people,
        button("FindMember", "Find by name", (48, 63), (25, 30), "people",
               body="{query:IndividualName.text}", enabled="IndividualName.text.length >= 2"),
        button("DryRun", "Dry run", (1, 16), (31, 36), "preview", body=intent, enabled=ready_to_submit),
        button("SubmitRequest", "Submit request", (16, 33), (31, 36), "submit",
               body=submission, enabled=ready_to_submit),
        label("Plan", (37, 48),
              f"({state}.preview?.steps || []).map(x => x.name + ' · ' + x.provider).join(String.fromCharCode(10))",
              overflow="SCROLL"),
    ]
    inventory = select("RequestInventory", "Request inventory", (1, 34), (49, 56),
                       f"({state}.workspace?.requests || []).map(x => ({{label:x.email,value:x.id}}))")
    binding(inventory, "onOptionChange",
            "resetWidget('ConfirmOffboard'); " + command("status", request_id="RequestInventory.selectedOptionValue"),
            trigger=True)
    controls += [
        inventory,
        button("RefreshStatus", "Refresh status", (34, 48), (51, 56), "status",
               request_id=f"RequestInventory.selectedOptionValue || {request_id} || {state}.lastCommittedRequestId",
               enabled=f"!!(RequestInventory.selectedOptionValue || {request_id} || {state}.lastCommittedRequestId)"),
        button("Approve", "Approve request", (48, 63), (51, 56), "approve",
               request_id=request_id, enabled=f"!!({request_id} && !{request}?.approved)"),
        label("Status", (57, 70),
              f"({request}?.steps || []).map(x => x.name + ' · ' + x.state).join(String.fromCharCode(10))",
              overflow="SCROLL"),
        button("Acknowledge", "Record Essentials invitation", (1, 24), (71, 76), "acknowledge",
               request_id=request_id,
               enabled=f"!!{request}?.steps?.some(x => x.name === 'collaboration' && x.state === 'awaiting_admin')"),
        label("EntitlementInventory", (77, 87),
              f"({request}?.entitlements || []).map(x => x.name + (x.revoked ? ' · revoked' : ' · active')).join(String.fromCharCode(10))",
              overflow="SCROLL"),
    ]
    credential = select("CredentialAction", "Credential action", (1, 18), (89, 96),
                        f"({request}?.credential_operations || []).map(x => ({{label:x,value:x}}))")
    controls += [
        credential,
        button("PlanCredential", "Plan credential action", (18, 35), (91, 96), "credential",
               body="{operation:CredentialAction.selectedOptionValue}", request_id=request_id,
               enabled=f"!!{request}?.credential_operations?.includes(CredentialAction.selectedOptionValue)"),
        widget("ConfirmOffboard", "CHECKBOX_WIDGET", (35, 49), (89, 96),
               label="Confirm organization offboarding", defaultCheckedState=False),
        button("Offboard", "Revoke organization access", (49, 63), (91, 96), "offboard",
               request_id=request_id, enabled=f"ConfirmOffboard.isChecked && !!{request}?.can_offboard"),
        label("RequestHistory", (98, 110),
              f"({request}?.history || []).slice(0,8).map(x => (x.step || 'request') + ' · ' + x.state).join(String.fromCharCode(10))",
              overflow="SCROLL"),
        transport,
    ]
    keep_position = {item["widgetName"] for item in service_widgets} | {"WorkspaceStatus"}
    for item in controls:
        if item["topRow"] >= 23 and item["widgetName"] not in keep_position:
            item["topRow"] += 14
            item["bottomRow"] += 14
    canvas.update(children=controls, bottomRow=1290, minHeight=1290)
    export["exportedApplication"]["name"] = "OrgWorks Native"
    return export


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("gateway_origin")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = Path(__file__).with_name("OrgWorks.json")
    with args.output.open("x") as target:
        json.dump(bind_native(json.loads(source.read_text()), args.gateway_origin), target, indent=2)
