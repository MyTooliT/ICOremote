"""``icoremote.service``: the remote target as a small web service (container)

Optional (``pip install icoremote[service]``). For hosts that run no
workspace backend, or for operators who want the S3 client out of another
process. The router (:func:`icoremote.service.router.create_router`) takes
small hooks, so an application with its own folder of recordings can mount the
same routes.
"""
