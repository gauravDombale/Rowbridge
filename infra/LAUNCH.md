# Putting Rowbridge online

Every step here is yours, and steps 1 to 3 cost money: about $16 a month for the server, plus its
disk and address. Nothing in this folder touches AWS until you run it. Check AWS's own prices first.

## 1. Protect the AWS account

1. Turn on two-factor sign-in for the root user.
2. In Billing, make a budget of $20 a month with an email alert.

## 2. Start the server

In EC2, launch an instance in the region you want, for example Mumbai:

- Ubuntu Server 26.04 LTS, 64-bit (Arm), type `t4g.medium`
- 20 GB gp3 disk, encrypted
- Under advanced details: metadata version V2 only, hop limit 1
- A security group that allows ports 80 and 443 from anywhere, and nothing else
- An IAM role with the policy `AmazonSSMManagedInstanceCore`
- No key pair. Session Manager replaces SSH

Then allocate an Elastic IP and attach it to the instance.

A domain is optional. Without one, use `<the IP>.sslip.io` as the site address.

## 3. Prepare the server

Open a Session Manager shell from the EC2 page. Copy the text of `infra/bootstrap.sh` into a file
there, read it, and run it:

```bash
sudo bash bootstrap.sh
sudo nano /opt/rowbridge/.env    # fill in SITE_ADDRESS and IMAGE_REPOSITORY
```

`IMAGE_REPOSITORY` is `ghcr.io/<your GitHub name>/rowbridge`, in small letters. The script has
already made new secrets. `ADMIN_TOKEN` is the one you need for the owner's button.

## 4. Let GitHub deploy, without a stored key

In IAM, add an identity provider: OpenID Connect, `https://token.actions.githubusercontent.com`,
audience `sts.amazonaws.com`. Then make a role that it may take, with this trust policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::ACCOUNT:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {"StringEquals": {
      "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub": "repo:OWNER/rowbridge:environment:production"
    }}
  }]
}
```

and these permissions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "ssm:SendCommand",
      "Resource": [
        "arn:aws:ec2:REGION:ACCOUNT:instance/INSTANCE",
        "arn:aws:ssm:REGION::document/AWS-RunShellScript"
      ]
    },
    {"Effect": "Allow", "Action": "ssm:GetCommandInvocation", "Resource": "*"}
  ]
}
```

In the GitHub repository's settings:

- Make an environment called `production`, with yourself as required reviewer.
- Add the repository variables (not in the environment, because Health reads one too) `AWS_REGION`, `AWS_ROLE_ARN`, `INSTANCE_ID` and `SITE_ADDRESS`. None is secret.

## 5. Deploy

Run the workflow **Deploy** and approve it. On the first run, GitHub creates the four image packages
as private, and the server cannot read them. Set each one to public, then run it again.

If a new version does not start, the server goes back to the one before. For that, every database
migration has to leave tables that the older version can still use.

## 6. Check it

- Do the demo on a phone, on mobile data.
- In a Session Manager shell, repeat the sandbox's checks on gVisor. While an import with generated
  code runs, `sudo docker inspect --format '{{.HostConfig.Runtime}}' $(sudo docker ps -q --filter name=rb-)`
  says `runsc`.
- Start six imports within an hour. The sixth is refused.
- Restart the server while a question is open, then answer it.
- Run the workflow **Health** once.

## 7. Turn on the AI

Set a low monthly limit in the Claude console first. Then set `LLM_MODE=live` and
`ANTHROPIC_API_KEY` in `/opt/rowbridge/.env`, and run **Deploy** again. The app itself stops at
`DAILY_LLM_BUDGET_USD`.

Groq works too: set `GROQ_API_KEY` and `MAPPER_MODEL=openai/gpt-oss-120b`. A free key allows about
one import a minute, so it is too small for a public site.

Gemini works too: set `GEMINI_API_KEY` and a `MAPPER_MODEL` such as `gemini-3.5-flash-lite`.
With a free Gemini key, Google may use what is sent to improve its products,
so use a paid one for a public site.
