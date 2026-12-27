Reminders support 1,024 characters. Failed network requests are retried on the next check. Missing users, deleted channels and denied access retire the reminder.

Each check delivers pending reminders in due-time order, oldest first. The worker uses cached Discord users and channels when available.

When a reminder is delivered, its links appear in the message body so Discord can show previews. Links inside angle brackets, code or spoilers stay in the reminder card.

`/show_reminders` displays a private table when it fits in one message. Longer lists use dated entries across private follow-up messages.
