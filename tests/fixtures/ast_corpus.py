# ruff: noqa
# Syntax corpus for the cross-version hash stability test. Parsed only, never imported.
import pytest


@pytest.mark.parametrize("a,b", [(1, 2), (3, 4)], ids=["x", "y"])
def test_params(a: int, b: int = 2, /, c=None, *args, d: "str" = "q", e, **kw) -> None:
    assert a < b <= 10 != c
    x = [i * 2 for i in range(3) if i]
    y = {k: v for k, v in zip("ab", (1, 2))}
    z = {i for i in x}
    g = (i for i in x)
    assert (n := len(x)) == 2, f"bad {n!r:>{a}} {b=} {x[0]:.2f} {'nested'}"
    s = b"bytes" + b"" if a else u"unicode"
    c2 = 1j + 1.0 + 0x10 + 1_000
    t = ..., None, True, False
    melt = "🫠"  # Unicode 14: repr() escapes this on Python 3.10 but not newer
    sl = x[1:2:3], x[::], x[:-1]
    lam = lambda q, *r, w=1, **kk: q
    del sl
    first, *rest = x
    x[0] += 1
    ann: int = 3
    return None


async def test_async(fixture):
    async with fixture as f, fixture:
        await f
    async for item in fixture:
        yield item
    result = [i async for i in fixture]
    return result


def test_control():
    global GLOBAL_X
    try:
        raise ValueError("x") from None
    except (ValueError, TypeError) as exc:
        pass
    except Exception:
        raise
    else:
        pass
    finally:
        pass
    with (open("a") as fa, open("b") as fb):
        pass
    while True:
        break
    else:
        pass
    for i in range(3):
        continue
    if not i:
        pass
    elif i is None:
        pass

    def inner():
        nonlocal i
        return i

    class Inner(Base, metaclass=Meta):
        attr = 1

        @property
        def p(self):
            return self.attr

    match command.split():
        case [action]:
            pass
        case [action, obj, *others]:
            pass
        case {"k": v, **rest}:
            pass
        case Point(x=0, y=0) | Point(1, 2):
            pass
        case None | True | -1 | 1 + 2j | "s" as cap:
            pass
        case _ if cap:
            pass


class TestCls:
    @pytest.mark.skip(reason="x")
    def test_m(self, *, kw_only: list[int] | None = None) -> dict[str, int]:
        assert {} == {**{}}, "msg"
        print(*[1], sep="", **{"end": ""})
        return {}

    def test_empty(self):
        pass

    def test_return_none(self):
        return
