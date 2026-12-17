"""Реестр поддерживаемых облачных провайдеров.

Чтобы добавить новый сервис — реализуйте Provider (base.py) и вставьте его перед DirectProvider.
"""

from .base import Provider
from .direct import DirectProvider
from .dropbox import DropboxProvider
from .gdrive import GoogleDriveProvider
from .github_release import GitHubReleaseProvider
from .gofile import GofileProvider
from .mailru import MailRuProvider
from .media import MediaProvider
from .mediafire import MediaFireProvider
from .mega import MegaProvider
from .pixeldrain import PixeldrainProvider
from .wetransfer import WeTransferProvider
from .yandex import YandexDiskProvider

PROVIDERS: list[Provider] = [
    MailRuProvider(),
    YandexDiskProvider(),
    GoogleDriveProvider(),
    DropboxProvider(),
    MegaProvider(),
    WeTransferProvider(),
    MediaFireProvider(),
    PixeldrainProvider(),
    GofileProvider(),
    GitHubReleaseProvider(),
    MediaProvider(),
    DirectProvider(),
]


def find_provider(url: str) -> Provider:
    for provider in PROVIDERS:
        if provider.matches(url):
            return provider
    return PROVIDERS[-1]
