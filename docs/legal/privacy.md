# Privacy Policy

Hireex is a local-first, self-hosted job-search tool. It runs on a computer or server you control, for your own use. This policy describes what the software does with data. It is not legal advice.

## Operator

The upstream project is operated by Alex Chernysh, an individual in Haifa, Israel. Sip Your Drink is his unincorporated studio name, not a registered company or limited-liability entity.

Privacy contact: hey@sipyourdrink.ltd.

If you host Hireex for other people, you are responsible for those users and for how that instance is operated.

## What a default local install stores

A default local install stores your profile, saved jobs, application history, notes, and settings in a local database on the machine you run it on and in private application files on that machine. The project does not operate a central service that collects your profile or CV.

- You control the data on your own machine. The app exports your own data with secrets removed. Its deletion action removes your private files and the user-owned records it can delete; any retained records are reported. Shared public job postings and a deletion audit record remain. Backups are separate copies under the instance operator's control.
- Hireex does not sell, rent, or share your personal data with advertising or data-broker services. There is no analytics, tracking, or account system operated by the project.

Uploaded CV file bytes are not stored. An unresolved onboarding draft may keep pasted text or text extracted from uploaded documents for recovery; that text is cleared after successful extraction, and the draft expires after 24 hours. The onboarding draft and model-key file are excluded from the privacy export.

Training and external analytics are off. The current application does not send your CV, profile, or fit feedback to a project training or analytics service. Fit feedback remains in your installation. This does not change an external provider's own data policies when you choose to send it a request.

## AI modes and external calls

You choose how AI features work. The modes are:

- `local`: AI calls go to the configured Ollama server on a loopback or private-network address. That server can run on the Hireex host or another machine on your network; it need not be the computer running your browser. No external AI provider is called by Hireex for this selection, and Hireex does not fall back to a cloud provider.
- `apple_local`: AI calls use Apple Foundation Models on a configured supported Mac. A Hireex server in Docker can send text to its explicitly configured Mac companion over the private network. Hireex does not fall back to a cloud provider.
- `none`: AI features are off. No external AI call is made.
- `own_key`: AI requests go to OpenRouter using your own key.
- `huggingface` and `cloudflare_workers_ai`: AI requests go to the selected service using your own token and, for Workers AI, your configured account.
- `openai_compatible` and `anthropic_compatible`: AI requests go to the exact compatible endpoint you saved, using the credential bound to that endpoint and protocol. A protocol label does not identify who operates that server.

For remote scoring, the profile fields and job text needed for the request reach that provider directly from your Hireex installation. Remote CV extraction sends the CV text only after explicit permission for that request. The onboarding wizard shows the saved destination and requires the separate Read my CV action; Continue and Skip do not send it for extraction. Unchecked, old or failed-attempt consent is not reused. The API also checks consent against the saved provider for each extraction.

The selected service's terms and privacy policy govern requests it receives. Hireex stores model credentials privately in your installation and does not return them in configuration views or privacy exports. The project does not pool, resell, or proxy keys through a central service and does not hold your key centrally. Switching to `local` or `none`, or removing the selected provider's key, prevents subsequent external AI calls under that configuration; it cannot recall a request already sent. An explicit model test can also contact the selected service.

Mail is unconfigured in the default local install. If an instance operator enables it, the configured delivery service also processes the data needed for that function. Hireex has no payment function and does not ask for or store payment details.

## Job sources

Public job sources are off by default. Hireex reads public postings only from the sources you turn on. Keep the original attribution with each posting, and follow the terms of the job boards you collect from and the laws that apply to you.

## Your rights and complaints

You do not have to give personal data to use a local install. In Israel, Section 11 of the Privacy Protection Law, 5741-1981, applies as described in the project legal review. Under the GDPR and Israeli law, you can ask for access, correction, or deletion, and for a portable copy where the law provides it. Write to hey@sipyourdrink.ltd and you will get a reply within 30 days. If you believe your privacy rights were infringed, you can complain to your local EU/EEA or UK data-protection authority, or in Israel to the Privacy Protection Authority (הרשות להגנת הפרטיות).

## Changes

If the software changes how it handles data, this document is updated with it.
