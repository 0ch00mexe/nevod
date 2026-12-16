"""Встроенная векторная иконка Nevod в стиле 0ch00mexe (без внешних файлов при сборке)."""

from __future__ import annotations

from .qt_compat import QByteArray, QIcon, QPixmap

ICON_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="128" height="128">
  <rect x="4" y="4" width="120" height="120" rx="22" fill="#131416" stroke="#2B2E33" stroke-width="2"/>
  <rect x="12" y="12" width="104" height="104" rx="15" fill="none" stroke="#222428" stroke-width="1"/>
  <g stroke="#686C74" stroke-width="2" stroke-linecap="square">
    <line x1="32" y1="34" x2="64" y2="54"/>
    <line x1="96" y1="34" x2="64" y2="54"/>
    <line x1="32" y1="34" x2="96" y2="34" stroke-dasharray="3 4"/>
    <line x1="32" y1="34" x2="48" y2="62"/>
    <line x1="96" y1="34" x2="80" y2="62"/>
    <line x1="48" y1="62" x2="80" y2="62"/>
  </g>
  <circle cx="32" cy="34" r="4" fill="#131416" stroke="#A1A5AE" stroke-width="2"/>
  <circle cx="64" cy="34" r="4.5" fill="#F2F2F4"/>
  <circle cx="96" cy="34" r="4" fill="#131416" stroke="#A1A5AE" stroke-width="2"/>
  <g stroke="#F2F2F4" stroke-width="3.5" stroke-linecap="square" stroke-linejoin="miter" fill="none">
    <line x1="64" y1="38" x2="64" y2="80"/>
    <polyline points="50,68 64,82 78,68"/>
  </g>
  <polyline points="28,78 28,96 100,96 100,78" fill="none" stroke="#F2F2F4" stroke-width="3.5" stroke-linecap="square" stroke-linejoin="miter"/>
  <line x1="40" y1="88" x2="54" y2="88" stroke="#686C74" stroke-width="2.5" stroke-linecap="square"/>
  <line x1="74" y1="88" x2="88" y2="88" stroke="#686C74" stroke-width="2.5" stroke-linecap="square"/>
</svg>"""


def make_app_icon() -> QIcon:
    pix = QPixmap()
    pix.loadFromData(QByteArray(ICON_SVG), "SVG")
    if pix.isNull():
        return QIcon()
    return QIcon(pix)
