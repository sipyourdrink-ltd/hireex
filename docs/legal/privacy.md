# Privacy Policy

Hireex is a local-first, self-hosted job-search tool. It runs on a computer or server you control, for your own use. This policy describes what the software does with data. It is not legal advice.

## Operator

The upstream project is operated by Alex Chernysh, an individual in Haifa, Israel. Sip Your Drink is his unincorporated studio name, not a registered company or limited-liability entity.

Privacy contact: hey@sipyourdrink.ltd.

If you host Hireex for other people, you are responsible for those users and for how that instance is operated. Whoever runs an installation is its operator. Check About this installation for the details supplied during setup. A private copy can show a local-use message. If someone else hosts the service and their details are missing, ask them for their contact information and privacy notice before adding personal data. The maintainer operates the website hireex.ai and the demo demo.hireex.ai, not installations run by other people.

## The website and the hosted demo

This policy describes the software. For website data, including the former cookieless page counter, see https://hireex.ai/privacy/. The separate demo at demo.hireex.ai runs on a server. It creates a temporary guest session lasting up to one hour and uses session and security cookies. Searches reach the server. Do not enter personal information. See the Demo Privacy Notice included with Hireex 0.8.

## What a default local install stores

A default local install stores your profile, saved jobs, application history, notes, and settings in a local database on the machine you run it on and in private application files on that machine. The project does not operate a central service that collects your profile or CV.

- You control the data on your own machine. The app exports your own data with secrets removed. When you delete your account, Hireex removes your private files, your records, sessions, sign-in links and invitations, and your email address. Whoever owns the installation keeps an owner record without an email address, so the installation still works. Administration log entries that name the account only by a random ID, and a record of the deletion, stay for up to 30 days. Shared public job postings remain. For a listing copied from another board, Hireex keeps the original public board name with the posting so it can honor a removal request after the collecting account is gone. This link contains no account details. Backups are separate copies under the instance operator's control.
- While Hireex is running, it removes old records by itself. Sign-in links go once they expire. Ended sessions and invitations, administration and run log entries, and notifications you read or dismissed go within 30 days.
- Hireex does not sell, rent, or share your personal data with advertising or data-broker services. A local install includes no analytics or tracking, and you do not need an account with the project to use it.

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

For remote scoring, the profile fields and job text needed for the request reach that provider directly from your Hireex installation. Hireex leaves out your name and removes the email addresses, phone numbers and web addresses it recognises in your profile. It does not recognise a street address written in a sentence. Hireex uses a free remote model in the background only after you allow it on the Data & privacy page. Requests to OpenRouter ask for providers that do not collect the data. Remote CV extraction sends the CV text only after explicit permission for that request. The onboarding wizard shows the saved destination and requires the separate Read my CV action; Continue and Skip do not send it for extraction. Unchecked, old or failed-attempt consent is not reused. The API checks the destination, model and settings revision for each extraction. If those change, confirm the new destination before trying again.

The selected service's terms and privacy policy govern requests it receives. Hireex stores model credentials privately in your installation and does not return them in configuration views or privacy exports. The project does not pool, resell, or proxy keys through a central service and does not hold your key centrally. Switching to `local` or `none`, or removing the selected provider's key, prevents subsequent external AI calls under that configuration; it cannot recall a request already sent. An explicit model test can also contact the selected service. When you choose Check key for OpenRouter, a standard Lite installation requests the public model list without a key. If it finds an eligible free model, it checks your key with OpenRouter before saving the recommended model and key. A configured catalog tool can supply the list instead.

Mail is unconfigured in the default local install. If an instance operator enables it, the configured delivery service also processes the data needed for that function. Hireex has no payment function and does not ask for or store payment details.

## Job sources

Public job sources are off by default. Regular searches use the sources you turn on. Keep the original attribution with each posting, and follow the terms of the job boards you collect from and the laws that apply to you.

Pack subscriptions are off by default. To preview a publisher's key, Hireex downloads the signed index over HTTPS before you confirm an import. When you confirm, Hireex fetches the index again and downloads the matching packs. Each index or pack host can see your Hireex server's outgoing IP address and which files it requests from that host.

If a pack contains job links, a confirmed import or a later subscription update can fetch postings from their original sources. Hireex skips links to sources you have turned off for regular searches. Scheduled updates require a confirmed first import, a pinned publisher key and an interval you set.

## Contact details inside job postings

A job posting can contain a recruiter's name, email address or phone number. Hireex stores the posting text as published, users of the same installation share it, and it can be sent to the AI provider you choose together with the rest of the posting. To have your details removed, ask the operator of that installation. For the search on hireex.ai, and for removing an employer from later Hireex releases, see https://hireex.ai/employers/.

## Giving data, purposes and recipients

Giving personal data is voluntary. You are under no legal duty to give it. Without a CV or profile, the features that compare jobs with you or draft text for you have less to work with.

The purposes are to find and rank jobs, to prepare application materials and to keep track of your applications.

The recipients are the operator who controls the server, the AI provider you choose if you choose one, the job sources and pack hosts your server contacts, and the mail service if the operator configured one. A request to a job source can include your search terms.

## Your rights and complaints

You can view and edit your profile, export your data and ask for account deletion in the app. In Israel, this notice is given under Section 11 of the Privacy Protection Law, 5741-1981. You can ask for access, correction or deletion. Israeli law provides for access and, in qualifying cases, correction or deletion. Where the GDPR applies, you can also ask for restriction or a portable copy under the conditions for those rights. You can object to processing based on legitimate interests for reasons related to your situation. If someone else runs your installation, ask that operator. For data the maintainer holds, such as email you sent him, write to hey@sipyourdrink.ltd and you will get a reply within 30 days or sooner where the law requires it. If you believe your privacy rights were infringed, you can complain to your local EU/EEA or UK data-protection authority, or in Israel to the Privacy Protection Authority (הרשות להגנת הפרטיות).

## Changes

If the software changes how it handles data, this document is updated with it.
