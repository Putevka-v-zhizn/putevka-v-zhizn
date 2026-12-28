from django import template
from django.conf import settings


register = template.Library()


@register.simple_tag
def admin_mailpit_url(user):
    if getattr(settings, "QA_ADMIN_DOMAIN", "") and not user.is_superuser:
        return ""
    return settings.MAILPIT_INBOX_URL
