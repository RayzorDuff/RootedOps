"""Render the existing portable export with a deployment-specific HTTPS panel."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit


def bind_panel(export, origin):
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username or url.password
            or url.path or url.query or url.fragment):
        raise ValueError("Panel origin must be an exact HTTPS origin")
    canvas = export["pageList"][0]["unpublishedPage"]["layouts"][0]["dsl"]
    canvas["bottomRow"] = 820
    canvas["children"] = [{
        "widgetName": "ProvisioningPanel", "widgetId": "ProvisioningPanel",
        "type": "IFRAME_WIDGET", "parentId": "0", "title": "OrgWorks provisioning",
        "source": origin + "/panel/", "leftColumn": 0, "rightColumn": 64,
        "topRow": 0, "bottomRow": 80, "parentColumnSpace": 12, "parentRowSpace": 10,
        "isVisible": True, "dynamicBindingPathList": [], "dynamicTriggerPathList": [],
    }]
    return export


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("origin")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = Path(__file__).with_name("OrgWorks.json")
    artifact = bind_panel(json.loads(source.read_text()), args.origin)
    with args.output.open("x") as target:
        json.dump(artifact, target, indent=2)
