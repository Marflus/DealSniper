"""Analyses payantes : une même demande n'est jamais faite, ni payée, deux fois.

Une analyse dure jusqu'à une minute et demie. Si la connexion se coupe entre-temps (téléphone verrouillé, Wi-Fi perdu),
elle se termine quand même ici ; l'interface renvoie alors sa demande avec le même numéro, et reçoit la réponse de la
première.
"""

from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from flask import Response, current_app, request

HEADER = "X-Request-Id"
KEPT = 50      # dernières réponses gardées en mémoire
WAIT_S = 600   # demande renvoyée pendant que la première tourne encore


def once(view: Callable[..., Any]) -> Callable[..., Response]:
    replies: dict[str, Future[tuple[bytes, int]]] = {}
    lock = threading.Lock()

    @functools.wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Response:
        number = request.headers.get(HEADER)
        if not number:
            return current_app.make_response(view(*args, **kwargs))
        with lock:
            first = number not in replies
            reply = replies.setdefault(number, Future())
            while len(replies) > KEPT:
                del replies[next(iter(replies))]
        if first:
            try:
                response = current_app.make_response(view(*args, **kwargs))
                reply.set_result((response.get_data(), response.status_code))
            except Exception as exc:
                reply.set_exception(exc)
        body, status = reply.result(WAIT_S)
        return current_app.response_class(body, status, mimetype="application/json")

    return wrapped
