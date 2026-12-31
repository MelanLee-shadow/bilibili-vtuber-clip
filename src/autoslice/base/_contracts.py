"""Shared optional `icontract` `require`/`ensure` decorators with executable stdlib fallback."""

from __future__ import annotations

import functools
import importlib
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])

if TYPE_CHECKING:  # pragma: no cover - static typing only
    class _IcontractNS:
        @staticmethod
        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...

        @staticmethod
        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]: ...

    require = _IcontractNS.require
    ensure = _IcontractNS.ensure
else:
    try:  # pragma: no cover - optional in minimal remote venv
        _ic = importlib.import_module("icontract")
        require, ensure = _ic.require, _ic.ensure
    except ImportError:  # pragma: no cover - executable stdlib fallback shim
        def _mk_contract(pred: Callable[..., Any], check_result: bool) -> Callable[[_F], _F]:
            def _dec(fn: _F) -> _F:
                sig = inspect.signature(fn)
                pnames = set(inspect.signature(pred).parameters)

                @functools.wraps(fn)
                def _wrap(*a: Any, **k: Any) -> Any:
                    bound = sig.bind(*a, **k)
                    bound.apply_defaults()
                    if not check_result and not pred(**{x: bound.arguments[x] for x in pnames if x in bound.arguments}):
                        raise AssertionError(f"precondition failed in {fn.__name__}")
                    res = fn(*a, **k)
                    if check_result:
                        env = {**bound.arguments, "result": res}
                        if not pred(**{x: env[x] for x in pnames if x in env}):
                            raise AssertionError(f"postcondition failed in {fn.__name__}")
                    return res

                return _wrap  # type: ignore[return-value]

            return _dec

        def require(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, False)

        def ensure(pred: Callable[..., Any], *_a: Any, **_k: Any) -> Callable[[_F], _F]:
            return _mk_contract(pred, True)

__all__ = ["ensure", "require"]
