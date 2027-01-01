"""Bind the native OrgWorks page to the session transport on the gateway."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit


SERVICE_META = {
    "mailbox": ("Organizational mailbox", "Mailbox (mailbox)"),
    "mailbox_access": ("Initial webmail access", "Webmail access (mailbox_access)"),
    "collaboration": ("Google Essentials invitation", "Essentials invite (collaboration)"),
    "activation": ("Google account activation", "Google activation (activation)"),
    "identity": ("Authentik identity", "Authentik identity (identity)"),
    "mailflow": ("MailFlow mailbox authorization", "MailFlow (mailflow)"),
    "contacts": ("Google Contacts consent", "Google Contacts (contacts)"),
    "credential_scope": ("Scoped mailbox credential", "Scoped credential (credential_scope)"),
}

PROVIDER_LABELS = {
    "purelymail": "PurelyMail",
    "google_workspace": "Google Workspace",
    "google_essentials": "Google Essentials",
    "authentik": "Authentik",
    "google_contacts": "Google Contacts",
    "mailflow_managed": "Managed MailFlow",
    "mailflow_gmail": "MailFlow Gmail",
}

STATE_LABELS = {
    "pending": "Pending",
    "running": "Running",
    "blocked": "Blocked",
    "completed": "Completed",
    "skipped": "Skipped",
    "awaiting_admin": "Awaiting admin",
    "awaiting_user": "Awaiting user",
    "retryable": "Retryable",
    "intervention": "Review required",
    "revoked": "Revoked",
    "pending_provider": "Provider action pending",
    "ambiguous": "Uncertain outcome",
    "confirmed": "Confirmed",
}

STEP_GUIDANCE = {
    "mailbox_access": "Account holder verifies initial webmail access via private handoff.",
    "collaboration": "Send Google Essentials invitation to the verified address, then record the administrator checkpoint.",
    "activation": "Account holder signs in to Google to complete activation.",
    "identity": "Account holder signs in through the approved Authentik source.",
    "contacts": "Account holder authorizes Google Contacts separately.",
    "mailflow": "Complete managed MailFlow assignment in MailFlow or via the private broker (or user Gmail consent).",
    "credential_scope": "Review provider credential capabilities; scoped issuance runs outside this browser page.",
}

CREDENTIAL_LABELS = {
    "issue": "Issue scoped credential (issue)",
    "rotate": "Rotate scoped credential (rotate)",
    "revoke": "Revoke scoped credential (revoke)",
}

ORG_LABELS = {
    "dank": "Dank Mushrooms, LLC",
    "psyche": "Rooted Psyche",
}

ORG_DOMAINS = {
    "dank": "dankmushrooms.net",
    "psyche": "rootedpsyche.org",
}


def widget(name, kind, columns, rows, **properties):
    return dict(
        widgetName=name,
        widgetId=name,
        parentId="0",
        type=kind,
        leftColumn=columns[0],
        rightColumn=columns[1],
        topRow=rows[0],
        bottomRow=rows[1],
        parentColumnSpace=12,
        parentRowSpace=10,
        isVisible=True,
        dynamicBindingPathList=[],
        dynamicTriggerPathList=[],
        **properties,
    )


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
    operator = f"({valid} ? {message}?.state?.operator : undefined)"
    request = f"{state}.request"
    request_id = f"{request}?.id"

    service_labels_js = json.dumps({k: v[0] for k, v in SERVICE_META.items()})
    provider_labels_js = json.dumps(PROVIDER_LABELS)
    state_labels_js = json.dumps(STATE_LABELS)
    step_guidance_js = json.dumps(STEP_GUIDANCE)
    credential_labels_js = json.dumps(CREDENTIAL_LABELS)
    org_labels_js = json.dumps(ORG_LABELS)
    org_domains_js = json.dumps(ORG_DOMAINS)

    def command(operation, *, body="undefined", request_id_expr="undefined"):
        return (
            "postWindowMessage({type:'orgworks-request', "
            f"operation:'{operation}', organization:Organization.selectedOptionValue, "
            f"body:{body}, requestId:{request_id_expr}}}, 'GatewayTransport', {origin_literal})"
        )

    def section_header(name, title, rows):
        return widget(
            name,
            "TEXT_WIDGET",
            (1, 63),
            rows,
            text=title,
            textAlign="LEFT",
            fontSize="0.875rem",
            fontStyle="BOLD",
            textColor="#0F172A",
            backgroundColor="#F1F5F9",
            borderColor="#CBD5E1",
            borderWidth="1",
            overflow="NONE",
        )

    def text_box(name, columns, rows, expression, *, font_size="0.875rem", text_color="#1E293B",
                 background_color=None, border_color=None, overflow="NONE", font_style=""):
        props = dict(textAlign="LEFT", fontSize=font_size, textColor=text_color, overflow=overflow)
        if font_style:
            props["fontStyle"] = font_style
        if background_color:
            props["backgroundColor"] = background_color
        if border_color:
            props["borderColor"] = border_color
            props["borderWidth"] = "1"
        item = widget(name, "TEXT_WIDGET", columns, rows, **props)
        binding(item, "text", expression)
        return item

    def button(name, label_text, columns, rows, operation, *, body="undefined",
               request_id_expr="undefined", enabled="true", variant="PRIMARY",
               button_color=None, visible_expr=None):
        default_color = "#1D4ED8" if variant == "PRIMARY" else "#334155"
        props = dict(text=label_text, buttonVariant=variant, buttonColor=button_color or default_color)
        item = widget(name, "BUTTON_WIDGET", columns, rows, **props)
        binding(item, "onClick", command(operation, body=body, request_id_expr=request_id_expr), trigger=True)
        binding(item, "isDisabled", f"!({valid} && {message}?.status !== 401 && ({enabled}))")
        if visible_expr is not None:
            binding(item, "isVisible", visible_expr)
        return item

    def select(name, label_text, columns, rows, source_expr, empty_label, *, placeholder=None):
        fallback_source = (
            f"(() => {{ const rows = {source_expr}; "
            f"return rows.length ? rows : [{{label:{json.dumps(empty_label)},value:''}}]; }})()"
        )
        item = widget(
            name,
            "SELECT_WIDGET",
            columns,
            rows,
            version=1,
            labelText=label_text,
            labelPosition="Top",
            optionLabel="label",
            optionValue="value",
            defaultOptionValue="",
            serverSideFiltering=False,
            isFilterable=True,
            placeholderText=placeholder or ("Choose " + label_text.lower()),
            dynamicPropertyPathList=[{"key": "sourceData"}],
        )
        binding(item, "sourceData", fallback_source)
        return item

    def table(name, columns, rows, data_expr, column_specs, *, search=False, pagination=False):
        primary_columns = {}
        column_order = []
        column_width_map = {}
        dynamic_bindings = [{"key": "tableData"}]
        for index, (col_id, col_label, width) in enumerate(column_specs):
            column_order.append(col_id)
            column_width_map[col_id] = width
            primary_columns[col_id] = {
                "id": col_id,
                "originalId": col_id,
                "alias": col_id,
                "label": col_label,
                "columnType": "text",
                "isVisible": True,
                "isCellVisible": True,
                "isCellDisabled": False,
                "isCellEditable": False,
                "isDerived": False,
                "isDisabled": False,
                "isDiscardVisible": True,
                "isSaveVisible": True,
                "index": index,
                "width": width,
                "horizontalAlignment": "LEFT",
                "verticalAlignment": "CENTER",
                "textColor": "#0F172A",
                "textSize": "0.875rem",
                "allowCellWrapping": True,
                "computedValue": (
                    "{{ (" + name + ".processedTableData || []).map((currentRow) => "
                    "(currentRow[" + json.dumps(col_id) + "])) }}"
                ),
            }
            dynamic_bindings.append({"key": f"primaryColumns.{col_id}.computedValue"})
        item = widget(
            name,
            "TABLE_WIDGET_V2",
            columns,
            rows,
            version=2,
            label="Data",
            tableData="{{ " + data_expr + " }}",
            primaryColumns=primary_columns,
            columnOrder=column_order,
            columnWidthMap=column_width_map,
            compactMode="SHORT",
            textSize="0.875rem",
            horizontalAlignment="LEFT",
            verticalAlignment="CENTER",
            borderColor="#CBD5E1",
            borderWidth="1",
            delimiter=",",
            defaultPageSize=0,
            defaultSelectedRowIndex=0,
            defaultSelectedRowIndices=[0],
            enableClientSideSearch=search,
            isVisibleSearch=search,
            isVisibleFilters=False,
            isVisibleDownload=False,
            isVisiblePagination=pagination,
            isSortable=True,
            dynamicPropertyPathList=[{"key": "tableData"}],
        )
        item["dynamicBindingPathList"] = dynamic_bindings
        return item

    def service_widget(name):
        return "Service" + name.title().replace("_", "")

    # Section 1: Organization and authenticated operator
    organization = widgets["Organization"]
    organization.update(
        version=1,
        leftColumn=1,
        rightColumn=29,
        topRow=12,
        bottomRow=19,
        defaultOptionValue="dank",
        serverSideFiltering=False,
        isFilterable=True,
        dynamicPropertyPathList=[{"key": "sourceData"}],
    )
    reset_services = "".join(f"resetWidget('{service_widget(name)}'); " for name in SERVICE_META)
    binding(
        organization,
        "onOptionChange",
        "(() => { resetWidget('ConfirmOffboard'); resetWidget('ExistingPerson'); "
        "resetWidget('RequestInventory'); resetWidget('CredentialAction'); "
        + reset_services
        + "return " + command("workspace") + "; })()",
        trigger=True,
    )

    session_status = text_box(
        "SessionStatus",
        (1, 37),
        (5, 11),
        f"!({valid}) ? "
        "(appsmith.mode === 'EDIT' ? "
        "'Developer editor preview — gateway transport connects only on the published Authentik-protected OrgWorks URL.' : "
        "'Connecting to OrgWorks gateway — open the published Authentik-protected OrgWorks URL if this persists.') : "
        f"({message}?.operation === 'logout' || {message}?.status === 401) ? 'OrgWorks session ended' : "
        f"{message}?.status === 403 ? 'Organization access denied' : "
        f"{message}?.status >= 400 ? ('OrgWorks could not complete this operation (HTTP ' + {message}?.status + ')') : "
        f"{message}?.refreshError ? (({{submit:'Request submitted', approve:'Request approved', "
        "acknowledge:'Checkpoint recorded', offboard:'Organization access revoked', "
        f"credential:'Credential action recorded'}}[{message}?.operation] || 'Operation recorded') "
        "+ '; refresh failed — use Refresh status') : "
        f"({{preview:'Dry run complete', people:'Members loaded', submit:'Request submitted', "
        "approve:'Request approved', status:'Status refreshed', acknowledge:'Checkpoint recorded', "
        "offboard:'Organization access revoked', "
        f"credential:'Credential action recorded'}}[{message}?.operation] || 'OrgWorks connected')",
        background_color="#EFF6FF",
        border_color="#BFDBFE",
        font_style="BOLD",
        font_size="0.8125rem",
    )

    operator_identity = text_box(
        "OperatorIdentity",
        (38, 63),
        (5, 11),
        f"!({valid}) ? "
        "(appsmith.mode === 'EDIT' ? 'Authenticated operator: Private Appsmith developer (editor only)' : 'Authenticated operator: Waiting for gateway session') : "
        f"({operator}?.display_name ? "
        f"('Authenticated operator: ' + {operator}.display_name + "
        f"(({operator}.organizations || []).length ? (' · Scope: ' + ({operator}.organizations || []).map(o => o.name + ' (' + o.code + ')').join(', ')) : ' · Scope: none')) : "
        "'Authenticated operator: Authentik session active')",
        background_color="#F8FAFC",
        border_color="#CBD5E1",
        font_size="0.8125rem",
    )

    workspace_status = text_box(
        "WorkspaceStatus",
        (1, 63),
        (19, 22),
        f"{state}.workspace ? "
        f"('Organization workspace loaded · ' + ({org_labels_js}[Organization.selectedOptionValue] || Organization.selectedOptionValue) + "
        f"' (' + ({org_domains_js}[Organization.selectedOptionValue] || '') + ') · ' + "
        f"({state}.workspace.services || []).length + ' services · ' + "
        f"({state}.workspace.requests || []).length + ' recent requests') : "
        f"({valid} && {message}?.status === 403 ? 'Access denied for the selected organization. Choose an authorized organization.' : "
        "(appsmith.mode === 'EDIT' ? 'Workspace data is unavailable in disconnected editor preview.' : 'Select an organization and click Load organization.'))",
        text_color="#334155",
    )

    # Section 2: Person and organizational account
    individual_name = widgets["IndividualName"]
    individual_name.update(
        leftColumn=1,
        rightColumn=31,
        topRow=27,
        bottomRow=34,
        placeholderText="Full name (e.g. Alex Rivera)",
    )
    mailbox_address = widgets["MailboxAddress"]
    mailbox_address.update(
        leftColumn=32,
        rightColumn=63,
        topRow=27,
        bottomRow=34,
    )
    binding(
        mailbox_address,
        "placeholderText",
        f"Organization.selectedOptionValue === 'dank' ? 'name@dankmushrooms.net' : 'name@rootedpsyche.org'",
    )

    existing_person = select(
        "ExistingPerson",
        "Existing member (optional — link instead of creating a new person)",
        (1, 46),
        (35, 42),
        f"({state}.people?.people || []).map(x => ({{label: x.display_name + (x.mailboxes?.length ? ' · ' + x.mailboxes.join(', ') : '') + (x.linked ? ' · linked' : ''), value: x.id}}))",
        "No matching members loaded — use Find by name to search",
        placeholder="Optional: select an existing member",
    )

    # Section 3: Service selection
    service_help = widget(
        "ServiceHelp",
        "TEXT_WIDGET",
        (1, 63),
        (47, 50),
        text="Select services for the active organization profile. Prerequisite steps are included automatically during Dry run and Submit request.",
        textAlign="LEFT",
        fontSize="0.8125rem",
        textColor="#475569",
        overflow="NONE",
    )
    service_widgets = []
    col_spans = [(1, 16), (17, 32), (33, 48), (49, 63)]
    for index, (name, (_full_title, checkbox_label)) in enumerate(SERVICE_META.items()):
        cols = col_spans[index % 4]
        top = 50 + 4 * (index // 4)
        checkbox = widget(
            service_widget(name),
            "CHECKBOX_WIDGET",
            cols,
            (top, top + 4),
            version=1,
            label=checkbox_label,
            alignWidget="LEFT",
            labelPosition="Right",
            defaultCheckedState=False,
        )
        binding(checkbox, "isVisible", f"!!{state}.workspace?.services?.some(row => row.name === '{name}')")
        service_widgets.append(checkbox)

    selected_services = "[" + ",".join(
        f"{service_widget(name)}.isChecked ? '{name}' : null" for name in SERVICE_META
    ) + "].filter(Boolean)"
    service_dependencies = (
        "(() => { "
        f"const profile = {state}.workspace?.services || []; "
        f"const selected = new Set(({selected_services}).filter(name => profile.some(row => row.name === name))); "
        "for (const name of selected) for (const dependency of "
        "profile.find(row => row.name === name)?.prerequisites || []) selected.add(dependency); "
        "return [...selected]; })()"
    )
    intent = "{email:MailboxAddress.text,services:" + service_dependencies + "}"
    submission = (
        "{...(" + intent + "),display_name:IndividualName.text,"
        "...(ExistingPerson.selectedOptionValue ? {existing_person:ExistingPerson.selectedOptionValue} : {})}"
    )
    ready_to_submit = f"{current} && !!{state}.workspace && ({selected_services}).length > 0"

    # Section 4: Provisioning preview
    step_order_js = json.dumps([
        "mailbox", "mailbox_access", "collaboration", "activation",
        "identity", "credential_scope", "mailflow", "contacts",
    ])
    preview_summary = text_box(
        "PreviewSummary",
        (35, 63),
        (63, 67),
        f"({state}.preview?.steps || []).length ? "
        f"('Dry-run plan ready: ' + ({state}.preview.steps || []).length + ' steps for ' + (MailboxAddress.text || 'entered address')) : "
        "'Run Dry run to inspect provider-specific steps and checkpoints before submitting.'",
        text_color="#334155",
    )
    plan_data = (
        f"(() => {{ const sMap = {service_labels_js}; const pMap = {provider_labels_js}; "
        f"const stMap = {state_labels_js}; const order = {step_order_js}; "
        f"return [...({state}.preview?.steps || [])].sort((a, b) => "
        "(order.indexOf(a.name) === -1 ? 99 : order.indexOf(a.name)) - (order.indexOf(b.name) === -1 ? 99 : order.indexOf(b.name))"
        ").map(x => ({ "
        "service: (sMap[x.name] ? sMap[x.name] + ' (' + x.name + ')' : x.name), "
        "provider: (pMap[x.provider] ? pMap[x.provider] + ' (' + x.provider + ')' : x.provider), "
        "checkpoint: (x.checkpoint ? (stMap[x.checkpoint] || x.checkpoint) + ' (' + x.checkpoint + ')' : 'Automated worker'), "
        "prerequisites: ((x.prerequisites || []).length ? x.prerequisites.map(p => sMap[p] ? sMap[p] + ' (' + p + ')' : p).join(', ') : 'None') "
        "})); })()"
    )
    plan_table = table(
        "Plan",
        (1, 63),
        (68, 94),
        plan_data,
        [
            ("service", "Service", 240),
            ("provider", "Provider", 210),
            ("checkpoint", "Checkpoint", 210),
            ("prerequisites", "Prerequisites", 240),
        ],
        pagination=True,
    )

    # Section 5: Request inventory
    inventory = select(
        "RequestInventory",
        "Request inventory",
        (1, 36),
        (99, 106),
        f"({state}.workspace?.requests || []).map(x => ({{label: x.email + ' · ' + x.display_name + (x.approved_at ? ' · Approved' : ' · Awaiting approval'), value: x.id}}))",
        "No requests recorded in this organization",
        placeholder="Choose a request to inspect or approve",
    )
    binding(
        inventory,
        "onOptionChange",
        "(() => { resetWidget('ConfirmOffboard'); return RequestInventory.selectedOptionValue ? "
        + command("status", request_id_expr="RequestInventory.selectedOptionValue")
        + " : undefined; })()",
        trigger=True,
    )

    # Section 6: Provisioning status and required actions
    selected_request_summary = text_box(
        "SelectedRequestSummary",
        (1, 63),
        (111, 116),
        f"{request}?.id ? "
        f"('Selected request: ' + {request}.display_name + ' · ' + {request}.email + "
        f"' · ID ' + {request}.id + ' · ' + ({request}.approved ? 'Approved' : 'Awaiting approval') + "
        f"' · ' + ({request}.association ? 'Linked to existing member' : 'New person record')) : "
        "'No request selected. Submit a new request above or choose one from Request inventory.'",
        background_color="#F8FAFC",
        border_color="#CBD5E1",
        font_style="BOLD",
        font_size="0.8125rem",
    )

    state_guide = widget(
        "StateGuide",
        "TEXT_WIDGET",
        (1, 63),
        (116, 120),
        text="States: pending = queued for worker · blocked = waiting for prerequisite steps · awaiting_admin = administrator checkpoint required · awaiting_user = account holder must complete step independently.",
        textAlign="LEFT",
        fontSize="0.8125rem",
        textColor="#475569",
        overflow="NONE",
    )

    status_data = (
        f"(() => {{ const sMap = {service_labels_js}; const pMap = {provider_labels_js}; "
        f"const stMap = {state_labels_js}; const guide = {step_guidance_js}; const order = {step_order_js}; "
        f"return [...({request}?.steps || [])].sort((a, b) => {{"
        "const sa = a.state === 'skipped' ? 1 : 0; const sb = b.state === 'skipped' ? 1 : 0; "
        "if (sa !== sb) return sa - sb; "
        "return (order.indexOf(a.name) === -1 ? 99 : order.indexOf(a.name)) - (order.indexOf(b.name) === -1 ? 99 : order.indexOf(b.name)); "
        "}).map(x => ({ "
        "step: (sMap[x.name] ? sMap[x.name] + ' (' + x.name + ')' : x.name), "
        "provider: (pMap[x.provider] ? pMap[x.provider] + ' (' + x.provider + ')' : x.provider), "
        "state: (stMap[x.state] ? stMap[x.state] + ' (' + x.state + ')' : x.state), "
        "action: (x.state === 'pending' ? 'Queued for worker execution after request approval.' : "
        "x.state === 'blocked' ? ('Waiting for prerequisites: ' + ((x.prerequisites || []).map(p => sMap[p] ? sMap[p] + ' (' + p + ')' : p).join(', ') || 'prior step')) : "
        "x.state === 'awaiting_admin' ? (guide[x.name] || 'Administrator checkpoint required.') : "
        "x.state === 'awaiting_user' ? (guide[x.name] || 'Account holder action required outside this gateway.') : "
        "x.state === 'completed' ? 'Completed in ledger.' : "
        "x.state === 'skipped' ? 'Not requested on this request.' : "
        "x.state === 'revoked' ? 'Revoked during organization offboarding.' : "
        "x.state === 'running' ? 'Active worker execution lease.' : "
        "x.state === 'retryable' ? 'Temporary failure — queued for worker retry.' : "
        "'Manual review required.') "
        "})); })()"
    )
    status_table = table(
        "Status",
        (1, 63),
        (121, 151),
        status_data,
        [
            ("step", "Step", 220),
            ("provider", "Provider", 190),
            ("state", "State", 180),
            ("action", "Explanation & required action", 320),
        ],
        pagination=True,
    )

    essentials_checkpoint_ready = (
        f"Organization.selectedOptionValue === 'dank' && "
        f"!!{request}?.steps?.some(x => x.name === 'collaboration' && x.state === 'awaiting_admin')"
    )
    acknowledge_button = button(
        "Acknowledge",
        "Record Essentials invitation",
        (1, 25),
        (152, 156),
        "acknowledge",
        request_id_expr=request_id,
        enabled=essentials_checkpoint_ready,
        visible_expr=essentials_checkpoint_ready,
    )
    checkpoint_notice = text_box(
        "CheckpointNotice",
        (26, 63),
        (152, 157),
        f"{essentials_checkpoint_ready} ? "
        f"('Administrator checkpoint ready for ' + {request}.email + ': verify the Google Essentials invitation, then click Record Essentials invitation.') : "
        f"({request}?.steps?.some(x => x.state === 'awaiting_admin') ? "
        "'Provider-side administrator action is pending outside this gateway (MailFlow admin or private credential broker). This page does not attest provider credentials.' : "
        f"({request}?.id ? 'No gateway administrator checkpoint is actionable for the selected organization and request.' : "
        "'Applicable administrator checkpoint controls appear here when required for the selected organization and request.'))",
        text_color="#334155",
        font_size="0.8125rem",
    )

    # Section 7: Entitlements
    entitlement_data = (
        f"(() => {{ const sMap = {service_labels_js}; "
        f"return ({request}?.entitlements || []).map(x => ({{ "
        "service: (sMap[x.name] ? sMap[x.name] + ' (' + x.name + ')' : x.name), "
        "status: (x.revoked ? 'Revoked (revoked)' : 'Active (active)') "
        "})); })()"
    )
    entitlement_table = table(
        "EntitlementInventory",
        (1, 63),
        (162, 178),
        entitlement_data,
        [
            ("service", "Service entitlement", 420),
            ("status", "Status", 240),
        ],
    )

    # Section 8: Credential management
    credential_notice = text_box(
        "CredentialNotice",
        (1, 63),
        (183, 187),
        f"(() => {{ const stMap = {state_labels_js}; const actions = {request}?.credential_actions || []; "
        f"if (actions.length) return 'Recorded credential actions: ' + actions.map(a => a.action + ' (' + (stMap[a.state] || a.state) + ' · ' + a.state + ')').join('; '); "
        f"if (!{request}?.id) return 'Select an approved Dank Mushrooms request with a reconciled mailbox to plan a credential action.'; "
        f"if (Organization.selectedOptionValue !== 'dank') return 'Credential broker planning is not configured for Rooted Psyche.'; "
        f"return ({request}?.credential_operations || []).length ? 'Choose a supported credential action below to record an operation for the private broker.' : "
        "'No credential action is currently available for this request (requires a reconciled mailbox entitlement and no open action).'; })()",
        text_color="#334155",
        font_size="0.8125rem",
    )
    credential_action = select(
        "CredentialAction",
        "Credential action",
        (1, 36),
        (187, 194),
        f"(() => {{ const labels = {credential_labels_js}; "
        f"return ({request}?.credential_operations || []).map(x => ({{label: labels[x] || x, value: x}})); }})()",
        "No credential actions available for this request",
        placeholder="Choose a credential action",
    )

    # Section 9: Request history
    history_data = (
        f"(() => {{ const sMap = {service_labels_js}; const stMap = {state_labels_js}; "
        f"return ({request}?.history || []).slice(0, 15).map(x => ({{ "
        "step: (x.step ? (sMap[x.step] ? sMap[x.step] + ' (' + x.step + ')' : x.step) : 'Request lifecycle (request)'), "
        "state: (stMap[x.state] ? stMap[x.state] + ' (' + x.state + ')' : x.state), "
        "actor: (x.actor || 'Worker / system'), "
        "recorded_at: (x.recorded_at ? String(x.recorded_at).slice(0, 19).replace('T', ' ') + ' UTC' : '') "
        "})); })()"
    )
    history_table = table(
        "RequestHistory",
        (1, 63),
        (199, 223),
        history_data,
        [
            ("step", "Event / Step", 240),
            ("state", "State", 200),
            ("actor", "Recorded by", 190),
            ("recorded_at", "Timestamp", 200),
        ],
        pagination=True,
    )

    # Section 10: Offboarding
    offboarding_summary = text_box(
        "OffboardingSummary",
        (1, 63),
        (228, 234),
        f"(() => {{ const sMap = {service_labels_js}; const oMap = {org_labels_js}; const stMap = {state_labels_js}; "
        f"const r = {request}; "
        "if (!r?.id) return 'Select an approved request to review the person, organization, and affected services before revoking organization access.'; "
        "const orgName = (oMap[r.organization] || r.organization) + ' (' + r.organization + ')'; "
        "const affected = (r.steps || []).filter(s => s.state !== 'skipped').map(s => sMap[s.name] ? sMap[s.name] + ' (' + s.name + ')' : s.name); "
        "const offRows = (r.offboarding || []).map(o => (sMap[o.step] || o.step) + ' (' + (stMap[o.state] || o.state) + ' · ' + o.state + ')'); "
        "if (r.can_offboard) return 'Offboarding target: ' + r.display_name + ' (' + r.email + ') · Organization: ' + orgName + "
        "' · Affected services: ' + (affected.join(', ') || 'none') + '. Revoking access removes organization membership, revokes active entitlements, and records pending provider cleanup.'; "
        "if (offRows.length) return 'Offboarding recorded for ' + r.display_name + ' (' + r.email + ') in ' + orgName + ' · Provider cleanup status: ' + offRows.join(', ') + '.'; "
        "return 'Offboarding is unavailable for ' + r.display_name + ' (' + r.email + ') in ' + orgName + ' (request must be approved with active organization membership and no running step lease).'; })()",
        background_color="#FEF2F2",
        border_color="#FECACA",
        text_color="#7F1D1D",
        font_size="0.8125rem",
    )

    confirm_offboard = widget(
        "ConfirmOffboard",
        "CHECKBOX_WIDGET",
        (1, 39),
        (235, 239),
        version=1,
        alignWidget="LEFT",
        labelPosition="Right",
        defaultCheckedState=False,
    )
    binding(
        confirm_offboard,
        "label",
        f"(() => {{ const oMap = {org_labels_js}; const r = {request}; "
        "return r?.id ? ('Confirm offboarding ' + r.display_name + ' (' + r.email + ') from ' + (oMap[r.organization] || r.organization)) : 'Confirm organization offboarding'; })()",
    )
    binding(
        confirm_offboard,
        "isDisabled",
        f"!({valid} && {message}?.status !== 401 && !!{request}?.can_offboard)",
    )

    # Transport iframe (unchanged architecture)
    transport = widget(
        "GatewayTransport",
        "IFRAME_WIDGET",
        (0, 2),
        (241, 243),
        title="OrgWorks session transport",
        source=gateway_origin + "/panel/native-transport",
    )
    binding(
        transport,
        "onMessageReceived",
        f"({valid} && {message}?.operation === 'session' && {message}?.status === 200) ? "
        f"(() => {{ {command('operator')}; return {command('workspace')}; }})() : undefined",
        trigger=True,
    )

    controls = [
        # 1. Organization and authenticated operator
        section_header("Section1Header", "1. Organization and authenticated operator", (1, 4)),
        session_status,
        operator_identity,
        organization,
        button("LoadWorkspace", "Load organization", (30, 46), (14, 18), "workspace"),
        button("Logout", "End OrgWorks session", (47, 63), (14, 18), "logout", variant="SECONDARY"),
        workspace_status,
        # 2. Person and organizational account
        section_header("Section2Header", "2. Person and organizational account", (23, 26)),
        individual_name,
        mailbox_address,
        existing_person,
        button(
            "FindMember",
            "Find by name",
            (47, 63),
            (37, 41),
            "people",
            body="{query:IndividualName.text}",
            enabled="IndividualName.text.length >= 2",
            variant="SECONDARY",
        ),
        # 3. Service selection
        section_header("Section3Header", "3. Service selection", (43, 46)),
        service_help,
        *service_widgets,
        # 4. Provisioning preview
        section_header("Section4Header", "4. Provisioning preview", (59, 62)),
        button("DryRun", "Dry run", (1, 16), (63, 67), "preview", body=intent, enabled=ready_to_submit),
        button("SubmitRequest", "Submit request", (17, 34), (63, 67), "submit", body=submission, enabled=ready_to_submit),
        preview_summary,
        plan_table,
        # 5. Request inventory
        section_header("Section5Header", "5. Request inventory", (95, 98)),
        inventory,
        button(
            "RefreshStatus",
            "Refresh status",
            (37, 50),
            (101, 105),
            "status",
            request_id_expr=f"RequestInventory.selectedOptionValue || {request_id} || {state}.lastCommittedRequestId",
            enabled=f"!!(RequestInventory.selectedOptionValue || {request_id} || {state}.lastCommittedRequestId)",
            variant="SECONDARY",
        ),
        button(
            "Approve",
            "Approve request",
            (51, 63),
            (101, 105),
            "approve",
            request_id_expr=request_id,
            enabled=f"!!({request_id} && !{request}?.approved)",
        ),
        # 6. Provisioning status and required actions
        section_header("Section6Header", "6. Provisioning status and required actions", (107, 110)),
        selected_request_summary,
        state_guide,
        status_table,
        acknowledge_button,
        checkpoint_notice,
        # 7. Entitlements
        section_header("Section7Header", "7. Entitlements", (158, 161)),
        entitlement_table,
        # 8. Credential management
        section_header("Section8Header", "8. Credential management", (179, 182)),
        credential_notice,
        credential_action,
        button(
            "PlanCredential",
            "Plan credential action",
            (37, 63),
            (189, 193),
            "credential",
            body="{operation:CredentialAction.selectedOptionValue}",
            request_id_expr=request_id,
            enabled=f"!!{request}?.credential_operations?.includes(CredentialAction.selectedOptionValue)",
        ),
        # 9. Request history
        section_header("Section9Header", "9. Request history", (195, 198)),
        history_table,
        # 10. Offboarding
        section_header("Section10Header", "10. Offboarding", (224, 227)),
        offboarding_summary,
        confirm_offboard,
        button(
            "Offboard",
            "Revoke organization access",
            (40, 63),
            (235, 239),
            "offboard",
            request_id_expr=request_id,
            enabled=f"ConfirmOffboard.isChecked && !!{request}?.can_offboard",
            button_color="#DC2626",
        ),
        transport,
    ]

    canvas.update(children=controls, bottomRow=2480, minHeight=2480)
    nav_detail = {
        "navigationSetting": {
            "showNavbar": True,
            "showSignIn": False,
            "orientation": "top",
            "navStyle": "stacked",
            "position": "static",
            "itemStyle": "text",
            "colorStyle": "light",
            "logoAssetId": "",
            "logoConfiguration": "applicationTitleOnly",
        }
    }
    export["exportedApplication"]["name"] = "OrgWorks Native"
    export["exportedApplication"]["unpublishedApplicationDetail"] = nav_detail
    export["exportedApplication"]["applicationDetail"] = nav_detail
    return export


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("gateway_origin")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = Path(__file__).with_name("OrgWorks.json")
    with args.output.open("x") as target:
        json.dump(bind_native(json.loads(source.read_text()), args.gateway_origin), target, indent=2)
