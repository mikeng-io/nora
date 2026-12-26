"""A domain of the installer's own for the web app: its certificate, and what is said about it, for
deploy.py."""

#: CloudFront takes certificates from this Region alone, wherever the stack is.
CERTIFICATES_IN = "us-east-1"
#: All that CloudFront takes. Unless they are named, AWS leaves out all but two of them.
KEYS = ["RSA_1024", "RSA_2048", "RSA_3072", "RSA_4096", "EC_prime256v1", "EC_secp384r1"]


def certificate_for(domain: str, acm, present: str = "") -> str:
    """The ARN of an issued certificate for this name, or for all names one level up, or nothing.
    The `present` one stays while it still fits."""
    fits = {domain, f"*.{domain.partition('.')[2]}"}
    found = [each["CertificateArn"]
             for page in acm.get_paginator("list_certificates").paginate(
                 CertificateStatuses=["ISSUED"], Includes={"keyTypes": KEYS})
             for each in page["CertificateSummaryList"]
             if fits & {each["DomainName"], *each.get("SubjectAlternativeNameSummaries", [])}]
    return present if present in found else next(iter(found), "")


def how_to_ask(domain: str) -> str:
    return (
        f"This AWS account has no issued certificate for {domain} in {CERTIFICATES_IN}. That is the "
        "Region where CloudFront looks for one, wherever Nora herself is. Ask for one, which costs "
        "nothing:\n"
        f"  aws acm request-certificate --region {CERTIFICATES_IN} --validation-method DNS "
        f"--domain-name {domain}\n"
        f"Then open Certificate Manager in the AWS console, in {CERTIFICATES_IN}. It shows a CNAME "
        "record for this certificate. Add that record where the DNS of your domain is kept, and "
        "leave it there. When the certificate says Issued, type the same command again. Nothing was "
        "changed.")


def passkeys_are_lost(before: str, now: str) -> str:
    return (
        f"The web app moves from {before} to {now}. Every passkey is lost, because a passkey "
        "works at one address only. People sign in at Telegram's page and add a new one; "
        "deploy/aws/README.md says how.")


#: What CloudFront says while the domain's record still leads to another distribution, one that is
#: deleted too.
RECORD_IN_THE_WAY = "incorrectly configured DNS record"
WHY_IN_THE_WAY = (
    "The DNS record of your domain still leads to another CloudFront address, perhaps that of a "
    "stack you took away. Delete that record, but not the one of the certificate, and wait some "
    "minutes. `make aws-up` prints the new one at the end.")


def record_is_left(domain: str) -> str:
    return (
        f"\nIf the DNS record of {domain} led to this stack, delete it where your DNS is kept: while it "
        "is there, AWS refuses the domain to a new stack. Leave the certificate and its own record.")


def record(page: str, host: str) -> str:
    """What the installer has to write into the DNS, or nothing when the page is at CloudFront's own
    address."""
    domain = page.removeprefix("https://")
    return "" if domain == host else (
        f"\n- The DNS record for your domain, if it is not there yet: CNAME, {domain} -> {host}\n"
        "  DNS only, with no proxy in front. Until it is there, the web app does not open.")
