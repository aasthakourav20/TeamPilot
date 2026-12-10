# FlowDesk 4.2 User Manual

FlowDesk customer support platform | Administrator and Agent Guide | Release 4.2 | TeamPilot Technologies

## 1. Overview

FlowDesk is a helpdesk for customer support teams. It turns customer emails, chats and WhatsApp messages into tickets, tracks response and resolution times against SLA targets, and gives customers a self-service knowledge base. Admins configure the workspace; agents work on tickets.

User roles:

- Admin: full access, including billing, security settings and integrations.
- Supervisor: manages agents, views, SLA policies and reports.
- Agent: works on tickets assigned to their groups.
- Light agent: can view tickets and add internal notes but cannot reply to customers. Light agents are free on all plans.

## 2. Getting started

1. Create your workspace at flowdesk.app/signup. Your workspace address is yourcompany.flowdesk.app.
2. Invite agents from Admin > Team > Invite. Invitations expire after 7 days.
3. Set business hours and holidays under Admin > Business Hours. SLA timers only run during business hours.
4. Connect your support mailbox by forwarding it to support@yourcompany.flowdesk.app.
5. Verify your sending domain by adding the SPF and DKIM records shown under Admin > Email > Domains. Until the domain is verified, replies are sent from the flowdesk.app address.

## 3. Tickets

Every ticket has a status:

- Open: waiting for an agent.
- Pending: waiting for the customer to reply. The SLA timer pauses.
- On hold: waiting for a third party or another team. The SLA timer pauses.
- Solved: the agent believes the issue is fixed. The customer can reopen it by replying.
- Closed: a solved ticket is closed automatically 4 days after it was solved and can no longer be reopened. A reply to a closed ticket creates a new linked ticket.

Priorities are Low, Normal, High and Urgent. Agents can merge duplicate tickets, add tags, and save filtered lists of tickets as views.

## 4. SLA policies

An SLA policy sets target times by priority. The default policy is:

| Priority | First response | Resolution |
|---|---|---|
| Urgent | 1 hour | 4 hours |
| High | 4 hours | 1 business day |
| Normal | 8 hours | 3 business days |
| Low | 1 business day | 5 business days |

Supervisors receive a warning when 80% of a target has passed and a breach notification when it is missed. You can create separate SLA policies for VIP customers under Admin > SLA Policies.

## 5. Automation

- Triggers run immediately when a ticket is created or updated, for example to route tickets from a VIP domain to a priority group.
- Automations are time-based and run once an hour, for example to send a reminder when a ticket has been pending for 3 days.
- Macros are saved sets of actions that an agent applies with one click, such as a standard reply plus a tag and status change.

## 6. Knowledge base

Publish help articles in categories and sections. Articles can be written in English and Hindi, and customers can rate each article as helpful or not helpful. FlowDesk suggests relevant articles to customers while they type a new request.

## 7. Integrations and API

- Slack: create tickets from Slack messages and get notifications for urgent tickets.
- WhatsApp Business: requires a verified Meta Business account. Replies outside the 24-hour customer service window must use an approved message template.
- Jira: link tickets to Jira issues and see the issue status inside the ticket.
- Salesforce: show account and opportunity details next to each ticket.
- REST API: create API keys under Admin > API. The rate limit is 600 requests per minute per workspace; requests above the limit receive HTTP 429.
- Webhooks: FlowDesk retries a failed webhook delivery 5 times with exponential backoff, then disables the webhook and emails the admins.

## 8. Reporting

The reporting dashboard shows ticket volume, first response time, resolution time, SLA compliance and agent workload. A customer satisfaction (CSAT) survey is emailed when a ticket is marked Solved. Any report can be exported as CSV.

## 9. Plans and limits

| Plan | Price | Includes |
|---|---|---|
| Starter | INR 799 per agent per month | Up to 5 agents, email and chat, 1 SLA policy |
| Growth | INR 1,499 per agent per month | Unlimited agents, WhatsApp, automations, multiple SLA policies |
| Enterprise | Custom pricing | SSO with SAML, audit logs, sandbox, 99.9% uptime SLA |

The maximum attachment size is 25 MB per file on all plans.

## 10. Troubleshooting

- Emails are not becoming tickets: check that forwarding to support@yourcompany.flowdesk.app is active and that the forwarded emails are not being caught by your mail server's spam filter.
- Customer replies show "via flowdesk.app": verify your sending domain (SPF and DKIM).
- SLA timer looks stopped: the ticket is Pending or On hold, or it is outside business hours.
- WhatsApp messages are not delivered: the 24-hour customer service window has closed. Send an approved template instead.
- An agent cannot log in: an admin can resend the invitation or reset the password from Admin > Team.
- Check service status at status.flowdesk.app and contact support@flowdesk.app for help.

## 11. What's new in 4.2

- AI reply suggestions for agents on the Growth and Enterprise plans.
- Bulk-apply macros to up to 100 tickets at once.
- Hindi knowledge base articles.
