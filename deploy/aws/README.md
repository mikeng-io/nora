# Nora on AWS

For whoever runs Nora in AWS. Three commands, typed in the root of this repository, do it:

| | |
|---|---|
| `make aws-up` | makes the installation, or brings it up to date |
| `make aws-status` | says what is there |
| `make aws-down` | takes it away |

[Deploy](#deploy) says what they need. A small
[CDK](https://docs.aws.amazon.com/cdk/v2/guide/home.html) app, `app.py`, writes the one CloudFormation
template they use. Its stack makes:

- **a private S3 bucket**, set up as [Files in Amazon S3](../../docs/operations/configuration.md#files-in-amazon-s3)
  asks, which also explains why. AWS chooses its name.
- **two sets of rights** (IAM policies) on that bucket: one for Nora, which reads, writes and
  deletes, and one for her public door, which reads and writes but deletes nothing.
- **the sign-in service**: Ory Kratos and Keto in one small Fargate task, at the versions and with
  the settings of [`deploy/ory/`](../ory/README.md). What Nora uses them for is in
  [Ory pinned surface](../../docs/operations/ory.md).
- **an address in front of it** (an API Gateway HTTP API) that lets only calls signed by the right
  AWS role through, and two sets of rights to call it.

- **the [web app](../../portal/README.md) and Nora's web API**
  ([`nora public-door`](../../docs/operations/configuration.md#the-public-api-door)) as one Lambda
  function, and a second function that brings her database's schema up to
  date before each new image and each change of the files is used. The pages are in the image, and
  [the file server that sends them at home](../portal/README.md) sends them here, with the same settings.
- **one address in front of both** (Amazon CloudFront). It keeps the web app's files near whoever opens it,
  as long as the file server's own headers allow, so that a visit does not wake the function once for each file.
  Pages, sign-in and all that Nora answers pass through and are never kept.
- **her work** ([`nora work-door`](../../docs/operations/work-door.md)) as a third function. A queue
  (Amazon SQS) starts it when she has recorded work: a message to answer, a reminder, a
  reflection. Once an hour a schedule has it look for work whose message was lost.
- **[her computer](#her-computer)**, on which she runs commands and works with files, for minutes at a time. It is made
  only when you switch it on.
- **an address for Telegram** as a fourth function, which
  [Telegram calls](../../docs/operations/work-door.md#let-telegram-call-her) with each message. It
  records the message and starts her work, and loads nothing else of Nora.

The web API and the last two begin [from a snapshot](https://docs.aws.amazon.com/lambda/latest/dg/snapstart.html): AWS
starts each once when you deploy, keeps its memory, and begins every run from that in about a second,
where a whole start takes 6 to 10. A setting that keeps one of the last two from starting fails the deploy.
The web API's snapshot holds her code alone: her files are read, and she is started, by the first call
of her API in each copy, because the web app has no address before that snapshot is made.

Signal and Discord need a bridge that always runs. The stack has none yet: it would be a second small
task, at about $13 a month in Singapore.

For a Nora on a machine of yours the stack makes no role: attach the rights to the one the machine has.
She signs her calls to the sign-in service as that role.

## What it costs

At list price, a month of 730 hours, with nobody signing in:

| | Singapore | N. Virginia |
|---|---:|---:|
| [Fargate](https://aws.amazon.com/fargate/pricing/), a quarter ARM CPU and 0.5 GB | $9.00 | $7.21 |
| [the task's public address](https://aws.amazon.com/vpc/pricing/) | $3.65 | $3.65 |
| [four secrets](https://aws.amazon.com/secrets-manager/pricing/) | $1.60 | $1.60 |
| [the private name the gateway finds it by](https://aws.amazon.com/route53/pricing/) | $0.50 | $0.50 |
| the secret with Nora's files | $0.40 | $0.40 |
| [her last two images](https://aws.amazon.com/ecr/pricing/), 0.5 GB each | $0.10 | $0.10 |
| [CloudFront](https://aws.amazon.com/cloudfront/pricing/pay-as-you-go/), up to 1 TB and 10 million requests | $0.00 | $0.00 |
| the hourly look for lost work, at about 10 seconds each | $0.17 | $0.17 |
| [three snapshots](https://aws.amazon.com/lambda/pricing/), by the memory of their functions | about $16 | about $16 |
| **together** | **about $31** | **about $29** |
| [Fargate Spot](https://aws.amazon.com/fargate/pricing/) in place of Fargate, with `MODE=test` | about $3 | about $2 |
| **together, with `MODE=test`** | **about $25** | **about $24** |

A test that is up for one day costs less than $1, and what is asked of the model. AWS changes the price of
Spot now and then.

The registry keeps up to five images, and the three older ones add at most $0.16. The
[functions](https://aws.amazon.com/lambda/pricing/) cost nothing while nobody calls them. A
thousand calls of the web API cost less than $0.01. A start of the web API from its snapshot is paid as
well: a thousand of them cost about $0.24, and about $0.07 more where Nora is then started. The first time a browser opens the web app it asks about
50 times, for 2.2 MB in all, and later only for what changes, because it keeps the rest. CloudFront answers for
the files it holds. The first visit in a part of the world, and the first after an update, still asks the function for
them, six at once, and can start six copies: a thousand such visits cost about $1.50. What a visit costs now is
not measured yet. A thousand starts of her work from its snapshot cost
$0.24. A thousand messages that she answers in 10 seconds each cost
about $0.30, which is an estimate, and what [the model](https://aws.amazon.com/bedrock/pricing/) takes
for them: with Ergo 2 to 5 cents for most messages. She also reflects on what was said, for about 20 cents each time. That
can be the largest part: one an hour, day and night, would be about $146 a month. AWS asks the queue for messages about 650,000 times a month, and
[the first million](https://aws.amazon.com/sqs/pricing/) are free.

CloudFront is paid as it is used, and an account's first 1 TB and 10 million requests each month are free, always.
Beyond that, a thousand first visits cost about $0.32 from Hong Kong or Singapore and $0.24 from the United States.
Its plans at a fixed price, the free one too, ask for a firewall, which this stack does not have, and AWS deletes no
distribution that is [in a plan](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html):
put it in one yourself, and `make aws-down` fails until you take it out.

A thousand answers leave about 0.5 GB of [traces](https://aws.amazon.com/cloudwatch/pricing/). An account
has 5 GB of logs a month free, and its first three dashboards, of which the stack makes one.

On top come [calls](https://aws.amazon.com/api-gateway/pricing/), at about $1 a million, logs and traces, which
are kept for 30 days, and the files, at about $0.025 a month for each GB
[in S3](https://aws.amazon.com/s3/pricing/). The database is paid where you have it, and the hourly
look wakes one that sleeps.

## Deploy

You need:

- **a PostgreSQL, version 18 or newer,** that answers over TLS with a certificate from a public authority,
  in the Region you install in, and its address with a role that may make roles and
  databases, and that owns the database in the address. Nearby is not enough: with Nora in Tokyo and
  her database in Singapore one question about who may do what took 6.1 seconds, she waits 5 for it, and
  so she let nobody in. On
  [Neon](https://neon.com/docs/connect/connect-from-any-app) that is the project's own role and
  database, not the one named `postgres`; copy the address with *Connection pooling* off:
  `postgresql://ROLE:PASSWORD@HOST/DATABASE`. One PostgreSQL server holds one installation: a second one
  would take over the sign-in databases of the first.
- **a sign-in to AWS on your machine**, as the
  [AWS command line](https://docs.aws.amazon.com/cli/latest/userguide/cli-chap-configure.html) and every other
  tool of AWS finds it. In practice it has to be an administrator's, because the stack makes roles and gives
  them rights.
- **[uv](https://docs.astral.sh/uv/), Docker and Node.js 22 or later.**

**1. Nora's four files,** as [the guide](../../docs/operations/configuration.md) describes them, in one
folder outside this repository. `make aws-up` puts them into one secret on AWS, without empty lines and
comments, because it holds at most 64 KB. `secret.toml` needs
`MEDIA_ENCRYPTION_KEY`, from `openssl rand -base64 32`: without it no function starts. Keep that key: her files are encrypted with it, and nobody
reads them without it. Leave out `endpoint` in `[media.rustfs]` and the two keys `kratos_admin_key_env`
and `keto_key_env`. The database, the bucket, the queue, the sign-in service, `[obs.tracing]` and
`portal_origin`, the web app's address, are filled in for you, and `[subagent]` is off. For her to answer on Telegram with Amazon's
model, `config.toml` also needs these values, in the tables that are there:

```toml
[platforms.signal]
enabled = false

[platforms.telegram]
enabled = true
webhook = true
account_key = "ANY-NAME"           # not "default"; keep it once chosen
base_url = "http://127.0.0.1:18094"

[providers.aws]
api = "bedrock-converse"
region = "REGION"

[llm]
provider = "aws"
model = "global.amazon.ergo-1.0"
reasoning_effort = "low"           # it takes no "none", and reasons as much with each of the others
max_tokens = 16000
defer_tools = true                 # or each question carries the description of every tool

[llm.limits]                       # a model that goes in circles is stopped here, and paid until here
turns = 9
total_tokens = 200000
output_tokens = 20000

[dreamer]
model = "global.amazon.ergo-1.0"
reasoning_effort = "medium"
max_tokens = 16000

[dreamer.budgets.cognition]
turns = 25
total_tokens = 1500000               # with what it only reads back, which is nearly all
output_tokens = 40000

[dreamer.budgets.review]
turns = 15
total_tokens = 300000
output_tokens = 20000

[judge]                            # must be another model than the one that reflects
model = "global.amazon.nova-2-lite-v1:0"

[lessons]
check_max_tokens = 8192

[media]
comprehension = false

[heartbeat]
enabled = true                     # for reminders

[computer]
enabled = true                     # leave it out, and she has none
```

She goes by the clock of `timezone` in `[cognition]`. `secret.toml` needs the four values of [Let
Telegram call her](../../docs/operations/work-door.md#let-telegram-call-her), whose first step makes the
bot. In `policy.toml` a Telegram group must name its persons: with `persons = "*"` she has no memory
there and says no reminder. A reminder also needs `proactive = true` on the room.

**The stack lets her call these two models and no other.** Ergo 1.0 answers in the room and reflects. Nova 2
Lite can answer too, with `reasoning_effort = "none"`, and is much weaker: [the ten sums](#her-computer) show
it.

**Try Ergo in your Region before you show her to anybody.** AWS limits how often an account may ask it, and does
not say how often in Service Quotas. On 2026-12-26 our account got about 35 answers in an hour from Singapore, and
then nearly every call was refused for more than half an hour, also one a minute. From N. Virginia 40 calls in
31 seconds were all answered. Her database has to be in the same Region.

Nova is not enough for a reflection. On the same 63 made-up events, both first stopped at a
limit of 600,000 tokens: Nova twice, for 25 and 37 cents, with one poor memory kept, and Ergo once,
with good ones. With 1.5 million Ergo finished, in 15 calls and for about 20 cents. Nova was not tried
with that limit. Nearly all that Ergo takes in is
[read back at 3 cents a million tokens](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-ergo-1-0.html).
Nova checks what Ergo learned, because one model may not judge itself.

**2. Bring her up.** In the root of this repository:

```bash
make aws-up FILES=../nora-files REGION=ap-southeast-1
```

It asks for the database's address and does not show it. Where nobody can type, put it into the variable
`DATABASE_ADDRESS`, and never on the line itself, which your shell keeps. It then

1. shows the account and the Region, and checks the files and the bot's token before it changes anything;
2. makes a registry for her images, which keeps the last five, and builds and sends the image, unless the one
   made of the same code is there;
3. writes the files into the secret `nora-files`, if they changed;
4. makes or updates the stack `Nora`. The first time took 12.5 minutes on a real one. AWS reads the template from a private
   bucket that is there only for that moment. Nothing secret is in the template;
5. [hands over the people](../../docs/engineering/managed-identity-handoff.md) in `identity.toml` and `policy.toml`.
   Here she knows them from the sign-in service, so what you change in those two files later does not change who
   they are or what they may do;
6. prints the address of the web app and what is left for you: steps 3 and 4, and the DNS record when you gave a
   domain.

**Type the same command again** after a change of the code, the files or the database's address, and after a
failure. It does only what is missing or changed. It needs the address again only when that has changed,
or when the first try failed.

| you may add | |
|---|---|
| `MODE=test` | for a trial: the sign-in service runs on [Fargate Spot](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-capacity-providers.html), and `make aws-down` [leaves nothing of hers](#take-it-away) |
| `DOMAIN=nora.example.org` | the web app opens at [a domain of your own](#a-domain-of-your-own), for which you need a certificate first |
| `STACK=NoraTest` | another name of at most 18 letters, digits and hyphens, for a second installation beside the first, with a PostgreSQL server of its own |
| `NORA_IMAGE=…` `PORTAL_IMAGE=…` | ready images for ARM of Nora and of her web app, in place of building them here, which is slow |

**Two modes.** Without a word it is `live`. In `test` everything is the same but the machine under the sign-in
service: AWS lends it for less and may take it back, with a warning of two minutes. The service then starts again
when AWS has room. Until then nobody signs in, and she may not answer. The people and their rights are in your
database and lose nothing. A stack stays in the mode it was made in, and one made without these commands is `live`.

**When it fails,** it prints the first thing that went wrong, what her functions said, and the names of the logs.
Correct it and type the same command again, `MODE=test` and `DOMAIN` included: a stack whose first try failed is
deleted and made anew.

- The usual reason for a failure at `Schema` is a wrong address of the database. When the address before it no
  longer works either, AWS cannot undo the update: choose *Continue update rollback* in the CloudFormation console,
  skip `Schema` there, and type the command again with the right address.
- The sign-in service makes a database and a role for each of its two parts, fills them, and starts. If it cannot,
  the reason is in the log group whose name starts with `Nora-SignInLog`.
- When something stops working after a good `up`, what keeps a function from starting is in the log group whose
  name starts with `Nora-FunctionLog`.
- Behind the web app's address, `/live` answers when the web API runs, and `/ready` once the database and
  the sign-in service answer too. When she cannot start, the page still opens, and both answer with
  `Runtime.ExitError`.

A new AWS account may run only 10 functions at once, which also protects the database. An older one
may run 1,000, and Neon's smallest database takes about 105 connections. Her work may run 20 times at
once, and a run that reads many rooms opens more than 5 connections, so an installation with many busy
rooms needs a larger database. On an older account, also keep the web app to
10 at once. One browser asks for up to six things at the same time, so with 10 one visitor is served in full, and
no stranger can take up all the runs your account has. The stack leaves this as you set it:

```bash
aws lambda put-function-concurrency --reserved-concurrent-executions 10 --function-name "$(
  aws cloudformation describe-stack-resource --stack-name Nora --logical-resource-id PublicDoor \
    --query StackResourceDetail.PhysicalResourceId --output text)"
```

**3. The web app.** Open the address that `make aws-up` printed in a browser. After a quiet time the page
is there in one to two seconds. What Nora answers follows later, because she is
started for the first call of her API: on a real stack the ways to sign in were there after 4.7 seconds on the
very first visit, after 2.7 and 3.6 on the first ones after an update, and after 0.7 when she was awake. Before
CloudFront kept the files, the very first took 6.7, and an awake one 1.0. Until she answers, the page that asks
who somebody is and the sign-in page say that she may be waking up. A page that is loaded again, or used by several people at
once, can reach another copy, which has that wait once more.

People sign in at [Telegram's own page](../../docs/operations/ory.md#signing-in-with-telegram). Follow its
steps with these differences:

- Under **Allowed URLs** goes this address, and then
  `/self-service/methods/oidc/callback`. Until it is there, Telegram's page says `redirect_uri required`.
- `sign_in_providers = ["telegram"]` goes into `[identity.managed]` of `config.toml`, and the two values into
  `secret.toml`. Then type `make aws-up` again.
- Somebody gets in only when they were handed over with their Telegram account.

A sign-in code goes only by Signal or WhatsApp, which this stack does not run, and the web app takes no code
that you make in the sign-in service yourself.

**The first admin** is somebody you choose among the people handed over. Make them one
[as described there](../../docs/engineering/managed-identity-handoff.md#bootstrap-the-first-admin), on your own
machine, with the values that `make aws-up` printed last. That command and the next one want the database's
address in another form, `postgresql+asyncpg://ROLE:PASSWORD@HOST/DATABASE?sslmode=verify-full`, in place of what
Neon writes after the database's name. `read -rs DATABASE_URL && export DATABASE_URL` keeps it out of your
shell's history.

Whoever has just signed in can add a passkey for this address. Somebody who manages something, the first
admin too, needs a [code](../../docs/operations/ory.md#passkeys-at-the-host) for their first one. Make it
in the same way. On a real stack the first admin, `show` and `code` worked; typing the code into the web app was
not tried.

```bash
uv run nora --config FOLDER/config.toml passkeys code "Ash" --by "Ash" --region REGION \
  --kratos-admin-url URL --kratos-public-url URL
```

`FOLDER` holds your four files. `show` and `remove` take
the same flags. If one says that it could not be finished or read, look first whether your role has
that policy.

**Without a domain of your own the address belongs to CloudFront's distribution**, and starts with letters that AWS
chooses. An update keeps it, also one that replaces the function. When the stack is deleted and made again, the
address is another one and every passkey is lost. [A domain of your own](#a-domain-of-your-own) stays the same.

**Two updates change it: one that gives the stack a domain or another domain, and that of a stack made before
CloudFront stood in front.** The web app then opens at the new `PublicDoorAddress`, nobody signs in at the old one
any more, and later updates keep the new one. While that update runs, for some minutes, she may answer at neither.
Afterwards:

- Put the new address under Telegram's **Allowed URLs**, as above. Until then nobody signs in there.
- For everybody who had a passkey, `remove` it first (`show` gives its id): until then Nora asks for it, and no
  browser can give it at the new address. Then they sign in at Telegram's page and add a new one. Somebody who
  manages something also needs a `code`, as above.
- A copy of the web app on a home screen stays at the old address: put it there again.

`TelegramAddress`, to which Telegram sends the messages, stays as it was.

**4. Telegram.** Give it the address that `make aws-up` printed for the webhook, and the secret, with
the command in step 5 of [Let Telegram call her](../../docs/operations/work-door.md#let-telegram-call-her).
It is the whole `url`, `/telegram` included.

## A domain of your own

The web app can open at a name that you choose, such as `nora.example.org`. Give it one on the first day if you can:
a passkey works at one address only, so all passkeys are lost when the address changes later. You need a domain,
and you must be able to add records to its DNS. Take a name below the domain, not the domain itself: most DNS
services allow no CNAME record there.

**1. Ask for a certificate,** in the Region `us-east-1`, also when Nora is in another one. CloudFront looks for it
only there. It costs nothing:

```bash
aws acm request-certificate --region us-east-1 --validation-method DNS --domain-name nora.example.org
```

Open Certificate Manager in the AWS console, in `us-east-1`. It shows a CNAME record for this certificate. Add
it to your DNS, and wait until the certificate says *Issued*. Leave this record there: AWS renews the certificate
by itself as long as it finds the record. A certificate you already have works too, if it is in `us-east-1` and
names the domain itself or all names one level up: `*.example.org` covers `nora.example.org`, but not
`a.nora.example.org`.

**2. Bring her up with the domain.** `make aws-up` finds the certificate by itself. When there is none, it says so
and changes nothing.

```bash
make aws-up FILES=../nora-files REGION=ap-southeast-1 DOMAIN=nora.example.org
```

**3. Add the DNS record** that it prints at the end: a CNAME from your domain to CloudFront's host name, which is
also the output `CloudFrontHost`. If your DNS service can put a proxy in front, as Cloudflare does, switch that off
for this record (*DNS only*). Until the record is there, the web app does not open.

**Later** you can leave `DOMAIN` out: the stack keeps the domain and the certificate it has. With another `DOMAIN`
the web app moves there, and `make aws-up` first says that the passkeys are lost. [Step 3 of the
deployment](#deploy) says what to do after a move. A stack that has a domain cannot go back to CloudFront's address.

**After `make aws-down`** delete the domain's record, which leads nowhere then: while it is there, AWS refuses the
domain to a new stack. The certificate and its own record stay, for the next time. When you make the stack again
with the same `DOMAIN`, CloudFront's host name is another one, so add the record that is printed then. The passkeys
should still work, because the address and your database are the same. That was not tried yet.

## Hand her a message

This is what Telegram does. With `ROOM` and `PERSON` as in `policy.toml` and `identity.toml`, and a new
`message_id` each time:

```bash
curl -i TELEGRAM_ADDRESS -H 'Content-Type: application/json' \
  -H "X-Telegram-Bot-Api-Secret-Token: $TELEGRAM_WEBHOOK_SECRET" -d '{"update_id": 1, "message": {
    "message_id": 1, "date": '"$(date +%s)"', "text": "Nora, hello",
    "chat": {"id": ROOM, "type": "supergroup", "title": "Home"},
    "from": {"id": PERSON, "is_bot": false, "first_name": "Ash"}}}'
```

It answers 200 once the message is recorded, and seconds later her reply is in the room. 401 is a wrong
secret. To start work without a message, put what
[the work door](../../docs/operations/work-door.md) takes on the queue, whose address is the output
`WorkQueue`:

```bash
aws sqs send-message --queue-url WORK_QUEUE --message-group-id sweep \
  --message-deduplication-id "$(uuidgen)" --message-body '{"kind": "sweep"}'
```

At most twenty pieces of work run at once, each for at most 30 minutes, and one room's follow each other.
On a new account it is ten, shared with the web API and Telegram's messages.
When a run ends without knowing what is left, the work stays recorded: the room's next message or the
hourly look takes it up. When a run is cut off, by its limit or a crash, AWS tries its message once more
after 30 minutes, and work under the same key waits until then.

## Her computer

With `enabled = true` in `[computer]` she can run commands and Python and work with files, on a machine of
[AgentCore Code Interpreter](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/code-interpreter-tool.html).
`make aws-up` makes it then, and takes it away when you switch it off again. Which one it is is filled in for
you; leave `[computer.scoped]` and `[computer.browse]` out. It has 2 processors and 8 GB, and Python 3.12
with pandas, numpy, matplotlib and openpyxl. Opening one and its first command took 3.7 seconds together, and a
later command from 0.2 seconds. AWS does not have it in
[every Region](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-vpc.html): in one without
it `make aws-up` says so before it changes anything, and all else of her works there.

**It is lent for one piece of work.** The first command opens a machine for the group, or for the person she
talks to in private. When she has answered it is ended, with all its files and whatever still runs. If her run
breaks off, the next one for the same people ends it, and AWS does after 15 minutes. While one room of a
unit uses it, another is told that it is busy. What must last she sends into the chat or keeps in her bucket.
A file goes in or out up to 16 MB.

**It reaches nothing.** It has no role in AWS and none of her credentials, and its network, which holds nothing
else, has no way out. So a program that came in with somebody's text can read what lies on
that one machine, and can send it nowhere but into the answer she reads. Two things of AWS's own answer inside
it, as measured on 2026-12-26: a clock, and a name service that gives every name, real or made up, no address.
It passes no question on: of six new names asked in there, none reached the name server of their zone, which
logged the same kind of question from outside within seconds. So a name cannot carry anything out. She installs nothing there and
downloads nothing: for the web she has her other tools. Only the function that does her work may use it.

**What it costs:** [$0.0895 for an hour of a processor and $0.00945 for an hour of a GB](https://aws.amazon.com/bedrock/agentcore/pricing/),
by the second and for what is used. A machine that is up for a minute costs at most half a cent, and nothing
costs anything while none is up.

**Try it, and measure it.** `computer_sums.json` holds ten made-up sums and tables with their right answers.
Ask her some in the group, and the same with the computer off. Then this prints for each piece of work how long
the machine took to open, how long each command took, and the cents of machine and model apart:

```bash
cd deploy/aws && uv run python computer_times.py --region ap-southeast-1 --stack Nora --hours 1
```

AWS's own meter, which it prints last, can be an hour late. On 2026-12-26 in Singapore, seven pieces of work
with Nova 2 Lite took 9 to 16 seconds each. A machine opened in 0.7 to 1.4 of them and cost less than 0.05 cents;
the model cost 4 to 7 cents at most. Of the ten sums Nova had 3 right with her computer and none without it. The
wrong ones were not the machine's: she often did not get to it, although she was asked to use it.

With Ergo in N. Virginia, the same day, all ten were right with her computer, in 13 to 28 seconds each, for 3.6 to
4.6 cents. Without it nine were right. For the tenth she sent six half sentences and no answer, for 29 cents. So
try yours on the ten sums before you show it, and ask for the computer by name: for a small sum she takes her
calculator. The command above counts at Nova's prices; give it Ergo's with `--prices`, and for what is taken in the
higher price of what AWS keeps to read back.

This runs on yours the tests that every computer of
hers has to pass, for a few cents, and one that tries to reach something from it:

```bash
ID="$(aws cloudformation describe-stack-resource --stack-name Nora --logical-resource-id Computer \
    --query StackResourceDetail.PhysicalResourceId --output text)"
NORA_TEST_CODE_INTERPRETER="$(aws bedrock-agentcore-control get-code-interpreter \
    --code-interpreter-id "$ID" --query codeInterpreterArn --output text)" \
  uv run pytest tests/contract/test_sandbox_runtime_contract.py -k "on_aws or on-aws"   # in the root
```

## See how she runs

In CloudWatch, the dashboard whose name starts with `Numbers` shows the calls, errors and duration of
her functions, the age of the oldest message in the queue, and the tokens the model read, read back
from what it kept, and wrote. An old message there means that her work is stuck.

Each piece of her work is one trace, in the log group whose name starts with `Nora-Spans`: which calls it
made, how long each took and how many tokens it used,
[without what anybody wrote](../../docs/operations/configuration.md#her-traces-on-aws). In CloudWatch's
Logs Insights, with that group chosen, this finds what took longest:

```
fields @timestamp, traceId, name, durationNano / 1000000 as milliseconds
| sort durationNano desc
| limit 20
```

`| filter traceId = "…"` in place of the last two lines shows all of one trace.

## For a Nora on a machine of yours

The stack's other outputs say what is left to do:

1. Attach `WritePolicy` to the role Nora runs as, and `DoorPolicy` to the public door's role if it
   has its own.
2. Put the four lines of `ConfigToml` into `config.toml`, in place of any `[media.rustfs]` table
   that is there. [The guide](../../docs/operations/configuration.md#files-in-amazon-s3) shows them,
   and says what else Nora needs to start with a bucket.
3. Attach `SignInAdminPolicy` to the role Nora runs as. Whoever has the policy can sign in as
   anybody, make people and change what they may do.
   `SignInPolicy` opens `/kratos-public/` and `/keto-read/` alone, which is not enough for her.
4. Put the lines of `SignInToml` into `config.toml`, in the table `[identity.managed]`, in place of
   the same keys there, and take out `kratos_admin_key_env` and `keto_key_env`.
   [On AWS](../../docs/operations/ory.md#on-aws) says what they do, and how and from where a new
   installation gets its first admin.

When the database's address or its password changes, type `make aws-up` with the new one in
`DATABASE_ADDRESS`. It starts the sign-in service and every function anew, because none reads it again by itself.

## How it is kept closed

- **Telegram's address** is open to the internet. A call without the secret you gave Telegram is
  answered 401, and nothing in it is read. The other doors in that function have no address.
  That function's AWS role lets it read who people are and what they may do, and put work on the queue.
  With it, it sees the files' names but cannot read or delete one, and has no call that changes a person.
  The function also holds the database's address, as her other functions do, so it can read and write
  what her database holds.
- **Her work** is started by the queue alone. It may read, write and delete the files, call every door of
  the sign-in service, put work on the queue, call the two models, and open, use and end her computer.

- The pasted address goes into AWS Secrets Manager, and the task's first step and Nora's functions read
  it. AWS makes every other credential, and each service gets its own alone.
- Every connection to the database checks its certificate.
- Kratos and Keto cannot open the database in the address, where Nora keeps her own data. Every
  other role that could log in still can; one you make later needs `GRANT CONNECT` on it.
- The task has a public address to reach the database and its images, because a NAT gateway costs
  more than all of this. Nothing on the internet can open a connection to it: only the gateway can.
- The four doors of Kratos and Keto listen inside the task only. A small nginx passes each call to
  the one door the gateway names in a header, which a caller cannot set. Keto also opens two ports
  of its own, 4468 and 4469, on every address of the task; the task's security group closes them.

- The web app's address is open to the internet. The pages are the same for everybody, and for all else
  Nora's door decides who gets in, as at home. It takes a change only from pages of that address.
- CloudFront keeps only what is asked for under `/assets/` and `/basemap/`, where the web app's files are, the same for
  everybody. An address written so that it leads out of there, like `/assets/..%2Fv1/`, can reach Nora's door, but
  nothing under these two is asked for with a cookie, a query or a sign-in, so what is kept can be nobody's own.
  Everything else, an address that is new to it too, goes to the function and is never kept.
- The function has an address of its own, which stays open and is printed nowhere. AWS can
  [close it to all but CloudFront](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-lambda.html),
  but then a browser must send a hash of all that it uploads or types, and the web app does not. A stranger who
  finds it gets there what they get at the web app's address: the same pages, and the same door. No browser signs in
  there, because the door takes that only from pages of the web app's address. Nothing trusts what a caller says of where they
  come from: the file server throws it away before the door sees it.
- The web app's function reads the files, the address of the database and the bucket, and may call every door of the
  sign-in service, because it opens people's sessions there. The server of the pages runs in the same
  function as the same user: it is given none of that, but a fault in it would open all of it. At home it
  stands alone.
- Each run of it answers one call at a time, and one is cut off after a minute. When the account
  has no run left, a call is refused.

## Take it away

```bash
make aws-down REGION=ap-southeast-1      # and STACK=… if you gave it a name
```

It goes by the mode the stack was made in, whatever you type now.

- **In `test`** it deletes the stack and all that AWS keeps without it: her files and their bucket, the images,
  the secret with the four files, at once and for good, and the logs. `make aws-status` then finds
  nothing, or only the network that is told of below.
  What a `live` stack of the same name has used stays, and is named.
- **In `live`** it deletes the stack alone, and prints the name of each thing that stays and still costs what it
  did: her files, the secret with the key that opens them, the images, and the logs, which empty themselves
  after 30 days. **To delete these too, for good, say so by the stack's name:** add `DELETE_DATA=Nora`. Look at
  `make aws-status` first: a registry or a secret that you made yourself under one of these names is on that list.
- **In both** it deletes a bucket named `nora-template-` and 16 digits or letters from a to f after it, which `up`
  leaves only when it was cut off.
- **In both** the network of [her computer](#her-computer) may stay for some hours, if she had one: AWS holds an
  address in it for that long after the computer is gone. It is empty and costs nothing. `make aws-down` names it,
  and deletes it when you type the same command again later. The same goes for one that is left when you switch
  the computer off or an update fails: `make aws-up` deletes it, and `make aws-status` says which one is in use.
  Until then each takes one of the 5 networks (VPCs)
  that an account has in a Region, unless AWS allows it more; a stack takes one, and one more for her computer.

The bucket's name starts with `nora-files`. A stack made again makes a new, empty bucket, and the web app has
another address, unless you gave it a domain of your own. Reminders that wait on AWS go with the stack in both
modes: the work itself is in your database.

**It never touches your database.** What Nora remembers, the people and their rights stay there, and a stack made
again with the same address finds them. To delete the people and their rights for good, run there
`DROP DATABASE kratos; DROP DATABASE keto;` and then `DROP ROLE kratos; DROP ROLE keto;`.

If a Nora on a machine of yours uses the stack, first put back what you had in `config.toml` for `[media.rustfs]`
and `[identity.managed]`, or take it out if you had nothing there, restart her, and detach the policies from their
roles. She does not start without her bucket, and no longer reaches the files in it.

## Check a change

```bash
uv run pytest               # the template, and the three commands on a made-up account, with nothing of AWS
uv run pytest test_run.py   # runs its task and functions in Docker, against a PostgreSQL with TLS
```

CI runs only the first. `uv run python app.py` writes the template alone, into `cdk.out/`.
