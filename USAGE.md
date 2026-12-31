# Lupa agent for Python

Watches lines, blocks of lines and exceptions in a running Python program and sends what it
captures to a Lupa server, where the web screen shows each run over the source. It speaks the same
protocol as the Java agent, so one server and one screen serve both.

Needs Python 3.12 or newer and nothing outside the standard library.

## Connect a program

Without changing its code:

```bash
export LUPA_SERVER=http://127.0.0.1:7400 LUPA_APP=orders LUPA_AGENT_KEY=the-key-the-server-printed
python -m lupa_agent app.py                 # a script
python -m lupa_agent -m uvicorn main:app    # anything you start with python -m
```

Or from the code, once, as early as you like:

```python
import lupa_agent
lupa_agent.start(server="http://127.0.0.1:7400", app="orders", key="...")
```

`start` never raises and never stops the program: if something is wrong it prints one line saying
why Lupa is off.

## Django and FastAPI

Start the server the way you always do, with `python -m lupa_agent` in front:

```bash
python -m lupa_agent -m uvicorn main:app --workers 4      # FastAPI, Starlette
python -m lupa_agent manage.py runserver                  # Django, development
python -m lupa_agent -m gunicorn shopsite.wsgi -w 4       # Django or any WSGI application
```

Every process that serves requests becomes an instance of the application: workers made by `fork`
(gunicorn) and workers started fresh (uvicorn with `--workers` or `--reload`, Django's reloading
development server) alike. Supervisors and reloaders that serve nothing stay out of the list.

What a capture shows is shaped for these frameworks:

- A request is written as its method, its path and what was submitted:
  `request=WSGIRequest{method="POST", path="/orders/", POST=QueryDict(size=4){...}}`.
- A Django query set is never run to look at it: `recent=QuerySet{model=Order, not run yet}`, or its
  rows once the application has fetched them. A watch does not change how many queries a view runs.
- Model instances and pydantic models are written field by field.
- Framework exceptions that carry no message show what they store:
  `HTTPException{status_code=404, detail="no such order"}`.
- A WSGI environment also carries the variables of the process, where database addresses and keys
  live; only the entries that describe the request are shown. Whether cookies,
  session ids and `Authorization` headers are masked depends on the names listed on the server's Settings page.

A view module that Django has not imported yet (it imports them on the first request) shows as
waiting; the watch is placed within a quarter of a second of the import.

In the web screen a Python module takes the place of a Java class: search for `shop.orders`, and
with `--sources` pointing at the checkout the server shows `shop/orders.py`. A script run directly
is known by its file name, `app` for `app.py`.

## What it does to the program

It is built on `sys.monitoring`. A watch switches line events on only for the functions it touches,
and a line nobody watches is switched off again the first time it runs. Measured on the machine the
checks run on:

| Case | Cost |
|---|---|
| Code with no watch in its function | none measurable |
| A watch elsewhere in the same file | none measurable |
| A watch inside a hot loop, with a condition that never holds | about 1.2 microseconds per pass |
| An exception watch somewhere, for each exception raised anywhere | about 0.1 microseconds |
| A FastAPI request (about 200 microseconds) with the agent and no watch | none measurable |
| The same request with a conditional watch on seven lines it runs, and an exception watch | about 50 microseconds more |

A watch ends by itself after its time or its number of captures, and ending or removing it switches
its events off.

## What it never does

- It never runs the program's own code to look at a value: no `__repr__`, `__str__`, property or
  query. Objects are written attribute by attribute from what the instance stores; a subclass of a
  built-in container or text type is read with the built-in type's own methods, not the subclass's.
- Values under the names listed on the server's Settings page are masked inside the process. That list
  starts empty, so fill it in (`password`, `token`, `secret`, `api_key`, `email`) before watching real
  traffic. Until the agent has reached the server it masks sensitive-looking names, card numbers, web
  tokens, e-mail addresses and phone numbers. `LUPA_MASK=iban,salary` adds names; `LUPA_SHOW=order,total` shows only
  the names listed; `LUPA_PII=show` leaves e-mail addresses and phone numbers out of those starting rules.
- An exception watch passes the very same exception on. It reports an exception when it leaves a
  function of the watched module, not when it is caught inside it.

## Limits

- Python 3.12 or newer only; on older versions `start` says so and does nothing.
- Lines at the top level of a module run once, at import, and cannot be watched; watches go on
  lines inside functions.
- A function written entirely on one line, or a lambda, is reported when it starts.
- A capture made inside a lambda body carries `.lambda` in the location,
  the way Java writes `Class.lambda`: `orders.lambda:11` is the body running, `orders:11` the
  line that hands the lambda over. Plain functions, methods and generator expressions add nothing to the location.
- Code that is not loaded yet shows as waiting and is picked up when its module is imported.
- No command line of its own yet: watches are set from the server's web screen or its HTTP interface.
- Checked with plain scripts, threads, generators, async functions, FastAPI on uvicorn and Django
  on its development server and on gunicorn (`scripts/check-python.sh`, `scripts/check-python-web.sh`).
  Not yet tried with Celery, Flask, gevent or eventlet workers, a real database server, or other
  tools that use `sys.monitoring` at the same time (a debugger or a coverage run may take its place).
- A program that already has a `sitecustomize` module of its own: the launcher's takes its place in
  the processes it starts. Call `lupa_agent.start()` from the code instead.
- `LUPA_DEBUG=1` writes out failures of the agent itself, which are otherwise swallowed.
