"""Remove the lock of a client type whose lock password is forgotten. Host only: it runs on the server laptop.

    .venv/bin/python manage.py removelock "Solar panel"                                        (laptop-only site)
    LEADWEB_ENV_FILE=~/LeadWebData/live.env .venv/bin/python manage.py removelock "Solar panel"   (Wi-Fi site)

Without a name it lists the locked client types. Rows are never touched; the removal is written to the audit log.
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from leads.models import AuditLog, ClientType


class Command(BaseCommand):
    help = "Remove the lock of a client type (host only). Without a name: list the locked ones."

    def add_arguments(self, parser):
        parser.add_argument("name", nargs="?", help="the client type's name, exactly as the site shows it")

    def handle(self, name=None, **options):
        locked = ClientType.objects.filter(locked_at__isnull=False).select_related("locked_by")
        if name is None:
            for client_type in locked:
                who = client_type.locked_by.username if client_type.locked_by else "someone"
                when = timezone.localtime(client_type.locked_at)
                self.stdout.write(f'"{client_type.name}": locked by {who} on {when:%d %b %Y, %H:%M} Nepal time')
            if not locked:
                self.stdout.write("No client type is locked.")
            return
        client_type = locked.filter(name=name).first()
        if client_type is None:
            raise CommandError(f'No locked client type is called "{name}". Run the command without a name to list them.')
        client_type.locked_at, client_type.locked_by, client_type.lock_password = None, None, ""
        client_type.save(update_fields=["locked_at", "locked_by", "lock_password"])
        AuditLog.objects.create(action="type.lock.removed", detail=f"client type {client_type.pk}: by the host, from the server")
        self.stdout.write(f'The lock of "{client_type.name}" is removed. Nothing else was changed.')
