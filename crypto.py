"""Cifra i nomi di categorie e prodotti salvati nel database.

Protegge il file del database e le sue copie, non da chi ha accesso anche alla chiave.
AES-SIV dà sempre lo stesso risultato per lo stesso nome nella stessa chat: così UNIQUE continua a
funzionare. owner_id entra nel calcolo, quindi tra chat diverse lo stesso nome dà risultati diversi.
"""
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

import config

_cipher = AESSIV(config.ENCRYPTION_KEY)


def encrypt(owner_id, name):
    return _cipher.encrypt(name.encode(), [str(owner_id).encode()])


def decrypt(owner_id, data):
    return _cipher.decrypt(data, [str(owner_id).encode()]).decode()
