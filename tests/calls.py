"""Functions whose calls a block watch has to tell apart."""
import asyncio


def handle(order, together):
    price = order * 10
    together.wait()
    tax = price // 10
    together.wait()
    return price + tax


def lambda_first(items):
    items = sorted(items, key=lambda item: -item)
    total = sum(
        item * 2
        for item in items)
    names = [str(item) for item in items]
    return total, names


def down(order):
    left = order - 1
    below = down(left) if left > 0 else 0
    return below + order


async def fetch(order):
    price = order * 10
    await asyncio.sleep(0.01)
    tax = price // 10
    await asyncio.sleep(0.01)
    return price + tax


def numbers(order):
    first = order
    yield first
    second = order * 2
    yield second


def looped(order):
    total = 0
    for i in range(order):
        step = i * 2
        total += step
    return total


def fails(order):
    if order > 0:
        raise ValueError("no order " + str(order))
