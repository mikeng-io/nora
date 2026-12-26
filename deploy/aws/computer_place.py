"""Where her computer can be, and the network it leaves behind, for deploy.py."""

#: The first zone, by its ID, of each Region in which AWS runs Code Interpreter in a network of ours:
#: https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html. One that is here
#: stays as it is: with another zone AWS would have to make a second computer under a name it has.
COMPUTER_ZONES = {region: f"{zone}-az1" for region, zone in {
    "us-east-1": "use1", "us-east-2": "use2", "us-west-1": "usw1", "us-west-2": "usw2",
    "ca-central-1": "cac1", "sa-east-1": "sae1", "eu-central-1": "euc1", "eu-west-1": "euw1",
    "eu-west-2": "euw2", "eu-west-3": "euw3", "eu-south-1": "eus1", "eu-south-2": "eus2",
    "eu-north-1": "eun1", "ap-south-1": "aps1", "ap-south-2": "aps2", "ap-northeast-1": "apne1",
    "ap-northeast-2": "apne2", "ap-southeast-1": "apse1", "ap-southeast-2": "apse2",
    "ap-southeast-5": "apse5", "ap-southeast-7": "apse7"}.items()}

#: What the commands call it, before its name.
NETWORK = "the network of her computer,"


def taken_down(network) -> None:
    """Deletes a network with all that the template puts into it. Where AWS still has an address in
    its subnet, that is refused first, and nothing is deleted."""
    for part in (*network.subnets.all(), *(
            group for group in network.security_groups.all() if group.group_name != "default")):
        part.delete()
    network.delete()
