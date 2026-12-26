"""What the template makes of a domain of the installer's own, and what it makes without one."""

import json

import pytest

NOTHING = {"Ref": "AWS::NoValue"}
CLOUDFRONT = {"Fn::GetAtt": ["WebApp", "DomainName"]}
DOMAIN = {"Ref": "Domain"}


def _as_made(part: object, given: bool) -> object:
    """A part of the template as AWS reads it when a domain is given, or none."""
    if isinstance(part, list):
        return [_as_made(each, given) for each in part]
    if not isinstance(part, dict):
        return part
    if part.get("Fn::If", [""])[0] == "HasDomain":
        return _as_made(part["Fn::If"][1 if given else 2], given)
    made = {key: _as_made(value, given) for key, value in part.items()}
    return {key: value for key, value in made.items() if value != NOTHING}


def test_without_a_domain_cloudfronts_own_address_and_certificate_are_used(template):
    for name in ("Domain", "Certificate"):
        assert template["Parameters"][name]["Default"] == ""
    assert template["Conditions"]["HasDomain"] == {"Fn::Not": [{"Fn::Equals": [DOMAIN, ""]}]}
    made = _as_made(template["Resources"], given=False)
    settings = made["WebApp"]["Properties"]["DistributionConfig"]
    assert not {"Aliases", "ViewerCertificate"} & set(settings)
    assert '{"Ref": "Domain"}' not in json.dumps(made)
    assert '{"Ref": "Certificate"}' not in json.dumps(made)
    assert "PORTAL" not in made["PublicDoor"]["Properties"]["Environment"]["Variables"]


def test_a_domain_and_its_certificate_reach_cloudfront(template):
    settings = _as_made(template["Resources"]["WebApp"], given=True)["Properties"][
        "DistributionConfig"]
    assert settings["Aliases"] == [DOMAIN]
    assert settings["ViewerCertificate"] == {
        "AcmCertificateArn": {"Ref": "Certificate"}, "SslSupportMethod": "sni-only",
        "MinimumProtocolVersion": "TLSv1.2_2021"}


@pytest.mark.parametrize(("given", "host"), [(True, DOMAIN), (False, CLOUDFRONT)])
def test_all_that_names_the_web_app_names_the_same_host(template, given, host):
    made = _as_made(template, given)
    address = {"Fn::Join": ["", ["https://", host]]}
    [written] = [each["Properties"]["Value"] for each in made["Resources"].values()
                 if each["Type"] == "AWS::SSM::Parameter"]
    assert written == made["Outputs"]["PublicDoorAddress"]["Value"] == address
    told = {name: made["Resources"][name]["Properties"]["Environment"]["Variables"].get("PORTAL")
            for name in ("PublicDoor", "Work", "Events")}
    assert told == {"PublicDoor": address if given else None, "Work": address, "Events": address}
    [task] = [each["Properties"] for each in made["Resources"].values()
              if each["Type"] == "AWS::ECS::TaskDefinition"]
    [kratos] = [each for each in task["ContainerDefinitions"] if each["Name"] == "kratos"]
    [settings] = [each["Value"] for each in kratos["Environment"] if each["Name"] == "SETTINGS"]
    parts = settings["Fn::Join"][1]
    assert [each for each in parts if isinstance(each, dict)] == [host, host]
    whole = json.loads("".join("HOST" if each == host else each for each in parts))
    passkey = whole["selfservice"]["methods"]["passkey"]["config"]["rp"]
    assert (passkey["id"], passkey["origins"]) == ("HOST", ["https://HOST"])
    # The record in the DNS leads to CloudFront, whatever the web app's address is.
    assert made["Outputs"]["CloudFrontHost"]["Value"] == CLOUDFRONT
