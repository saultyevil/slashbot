Reminders support 1,024 characters. Failed network requests are retried on the next check. Missing users, deleted channels and denied access retire the reminder.

Each check delivers pending reminders in due-time order, oldest first. The worker uses cached Discord users and channels when available.

`/show_reminders` displays a private table when it fits in one message. Longer lists use dated entries across private follow-up messages.
