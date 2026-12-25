import pytest

import archive
import common

DUMP = b"""CREATE TABLE public.res_users (
    id integer
);
COPY public.res_users (id, "order") FROM stdin;
1\tCREATE INDEX no
CREATE INDEX in_data ON public.res_users
COPY public.fake (id) FROM stdin;
\\\\.
\\.
COPY public."odd name" (id) FROM stdin;
\\.
COPY public.no_columns  FROM stdin;

\\.
ALTER TABLE ONLY public.res_users
    ADD CONSTRAINT res_users_pkey PRIMARY KEY (id);
CREATE UNIQUE INDEX login ON public.res_users USING btree (id);
-- PostgreSQL database dump complete
"""


def lines(data):
    return data.splitlines(keepends=True)


def test_rows_are_counted_per_table_and_data_is_never_read_as_sql():
    assert archive.read_dump(lines(DUMP)) == {
        "tables": 1,
        "rows": {"public.res_users": 4, 'public."odd name"': 0, "public.no_columns": 1},
        "indexes": 1,
        "constraints": 1,
    }


@pytest.mark.parametrize(
    "data",
    [
        DUMP.replace(b"-- PostgreSQL database dump complete\n", b""),
        DUMP.split(b"\\.\nALTER")[0] + b"-- PostgreSQL database dump complete\n",
        DUMP.replace(b"COPY public.no_columns ", b"COPY public.a;b "),
    ],
)
def test_a_dump_that_cannot_be_checked_is_refused(data):
    with pytest.raises(common.Failure):
        archive.read_dump(lines(data))
