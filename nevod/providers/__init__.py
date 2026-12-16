"""Реестр поддерживаемых облачных провайдеров.

Чтобы добавить новый сервис — реализуйте Provider (base.py) и вставьте его перед DirectProvider.
"""

from .base import Provider
from .direct import DirectProvider
from .dropbox import DropboxProvider
from .gdrive import GoogleDriveProvider
from .mailru import MailRuProvider
from .mega import MegaProvider
from .yandex import YandexDiskProvider

PROVIDERS: list[Provider] = [
    MailRuProvider(),
    YandexDiskProvider(),
    GoogleDriveProvider(),
    DropboxProvider(),
    MegaProvider(),
    DirectProvider(),
]


def find_provider(url: str) -> Provider:
    for provider in PROVIDERS:
        if provider.matches(url):
            return provider
    return PROVIDERS[-1]
