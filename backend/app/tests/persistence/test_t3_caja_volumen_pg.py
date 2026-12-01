"""T3 de la F7 PR 7.1: volumen del libro, el resumen y el CSV contra Postgres real (M3, M7, M9, §14.6).

El oráculo de los totales sale de `payments` con SQL directo (no de `cash_movements` ni del código
de la app), así que un error compartido de la base común del resumen y del libro igual se ve.
Datos sintéticos; el relleno masivo se inserta con el superusuario clonando pagos reales.
"""
# ruff: noqa: E501, F811, E731

import csv
import io
import time as reloj
from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.tests.persistence.test_t3_caja_concurrencia_pg import (  # noqa: F401
    CORDOBA,
    _clave,
    _iso,
    _sql,
    _terminado,
    fabrica,
    http,
    lav,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio(loop_scope="session")]

DIA = date(2026, 11, 10)


async def _relleno(admin, tenant, job_id: str, n: int, medios: tuple[str, str]):
    """n pagos `SALDO`/`PROPINA` clonados de uno real, repartidos por todo el día local."""
    inicio = datetime.combine(DIA, time(0), tzinfo=CORDOBA)
    async with admin.begin() as conn:
        from sqlalchemy import text  # noqa: PLC0415

        await conn.execute(
            text(
                """
                CREATE TEMP TABLE tp ON COMMIT DROP AS
                SELECT p.*, g AS _g FROM payments p, generate_series(1, :n) g
                WHERE p.id = (SELECT id FROM payments WHERE job_id = :j AND kind = 'SALDO' LIMIT 1)
                """
            ),
            {"n": n, "j": job_id},
        )
        await conn.execute(
            text(
                """
                UPDATE tp SET
                  id = CAST(md5('p' || _g::text || :t) AS uuid),
                  idempotency_key = 'bulk-' || _g::text,
                  kind = CASE WHEN _g % 7 = 0 THEN 'PROPINA'::payment_kind ELSE 'SALDO'::payment_kind END,
                  payment_method_id = CASE WHEN _g % 2 = 0 THEN CAST(:m1 AS uuid) ELSE CAST(:m2 AS uuid) END,
                  commission_bps = CASE WHEN _g % 2 = 0 THEN 0 ELSE 500 END,
                  amount_cents = 3333 + _g,
                  occurred_at = CAST(:ini AS timestamptz) + ((_g * 17) % 86400) * interval '1 second'
                """
            ),
            {"t": str(tenant), "m1": medios[0], "m2": medios[1], "ini": inicio},
        )
        await conn.execute(
            text(
                "UPDATE tp SET commission_cents = ((amount_cents * commission_bps) + 5000) / 10000"
            )
        )
        cols = ", ".join(
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'payments' ORDER BY ordinal_position"
                    )
                )
            ).all()
        )
        await conn.execute(text(f"INSERT INTO payments ({cols}) SELECT {cols} FROM tp"))  # noqa: S608
        mcols = [
            r[0]
            for r in (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'cash_movements' ORDER BY ordinal_position"
                    )
                )
            ).all()
        ]
        # Un movimiento por pago clonado, copiando uno real (el del SALDO sembrado).
        ref = (
            await conn.execute(
                text(
                    "SELECT cm.id FROM cash_movements cm JOIN payments p ON p.id = cm.payment_id "
                    "WHERE p.job_id = :j AND p.kind = 'SALDO' AND p.idempotency_key NOT LIKE 'bulk-%' LIMIT 1"
                ),
                {"j": job_id},
            )
        ).scalar_one()
        sel = []
        for c in mcols:
            sel.append(
                {
                    "id": "CAST(md5('m' || tp._g::text || :t) AS uuid)",
                    "payment_id": "tp.id",
                    "idempotency_key": "tp.idempotency_key",
                    "amount_cents": "tp.amount_cents",
                    "payment_method_id": "tp.payment_method_id",
                    "occurred_at": "tp.occurred_at",
                    "kind": "(CASE WHEN tp.kind = 'PROPINA' THEN 'PROPINA' ELSE 'COBRO' END)::cash_movement_kind",
                }.get(c, f"cm.{c}")
            )
        await conn.execute(
            text(
                f"INSERT INTO cash_movements ({', '.join(mcols)}) "  # noqa: S608
                f"SELECT {', '.join(sel)} FROM cash_movements cm, tp WHERE cm.id = :ref"
            ),
            {"ref": ref, "t": str(tenant)},
        )


@pytest.mark.parametrize("n", [5_000, 10_050])
async def test_volumen_libro_resumen_y_csv_coherentes(http, lav, pg_admin_engine, pg_tenant_a, n):
    lv, cab = lav
    # etiqueta hostil para el CSV (inyección de fórmulas) y otra con coma/comillas
    jid = await _terminado(http, lv, cab)
    ahora = datetime.combine(DIA, time(12), tzinfo=CORDOBA)
    r = await http.post(
        f"/v1/jobs/{jid}/payments",
        json={
            "occurred_at": _iso(ahora),
            "payment_method_id": str(lv.efectivo),
            "amount_cents": 1000,
        },
        headers={**cab, **_clave()},
    )
    assert r.status_code == 200, r.text
    t = await http.post(
        f"/v1/jobs/{jid}/tips",
        json={
            "occurred_at": _iso(ahora),
            "amount_cents": 777,
            "payment_method_id": str(lv.credito),
        },
        headers={**cab, **_clave()},
    )
    assert t.status_code == 200, t.text
    await _relleno(pg_admin_engine, pg_tenant_a, jid, n, (str(lv.efectivo), str(lv.credito)))

    # Oráculo: SQL sobre payments, independiente de cash_movements.
    inicio = datetime.combine(DIA, time(0), tzinfo=CORDOBA)
    fin = inicio + timedelta(days=1)
    q = (
        lambda extra: (  # noqa: E731
            "SELECT coalesce(sum(amount_cents),0), coalesce(sum(commission_cents),0), count(*) "
            "FROM payments WHERE voided_at IS NULL AND occurred_at >= :a AND occurred_at < :b "
            + extra
        )
    )
    sal = (await _sql(pg_admin_engine, q("AND kind = 'SALDO'"), a=inicio, b=fin))[0]
    pro = (await _sql(pg_admin_engine, q("AND kind = 'PROPINA'"), a=inicio, b=fin))[0]
    esperado_filas = sal[2] + pro[2]
    assert esperado_filas == n + 2

    t0 = reloj.perf_counter()
    d = await http.get("/v1/cash/day", params={"date": DIA.isoformat()}, headers=cab)
    t_dia = reloj.perf_counter() - t0
    assert d.status_code == 200, d.text
    d = d.json()
    assert d["collected_cents"] == sal[0]
    assert d["tips_cents"] == pro[0]
    assert d["cash_cents"] == sal[0] + pro[0]
    assert d["commissions_cents"] == sal[1] + pro[1]  # M7: suma de comisiones por pago
    assert d["net_cents"] == d["cash_cents"] - d["commissions_cents"]
    por_medio = {m["payment_method_id"]: m for m in d["methods"]}
    for medio in (lv.efectivo, lv.credito):
        fila = (
            await _sql(
                pg_admin_engine,
                "SELECT coalesce(sum(amount_cents),0), coalesce(sum(commission_cents),0) FROM payments "
                "WHERE voided_at IS NULL AND occurred_at >= :a AND occurred_at < :b "
                "AND payment_method_id = :m",
                a=inicio,
                b=fin,
                m=medio,
            )
        )[0]
        assert por_medio[str(medio)]["net_cents"] == fila[0]
        assert por_medio[str(medio)]["commission_cents"] == fila[1]

    # Libro paginado: todas las páginas, sin repetidos ni huecos, mismo total que el resumen.
    vistos: dict[str, int] = {}
    por_metodo: dict[str, int] = {}
    offset = 0
    t0 = reloj.perf_counter()
    paginas = 0
    while True:
        r = await http.get(
            "/v1/cash/movements",
            params={"from": DIA.isoformat(), "to": DIA.isoformat(), "limit": 200, "offset": offset},
            headers=cab,
        )
        assert r.status_code == 200, r.text
        pag = r.json()
        assert pag["total"] == esperado_filas
        paginas += 1
        for m in pag["items"]:
            assert m["id"] not in vistos, "movimiento repetido entre páginas"
            vistos[m["id"]] = m["amount_cents"]
            por_metodo[m["payment_method_id"]] = (
                por_metodo.get(m["payment_method_id"], 0) + m["amount_cents"]
            )
        offset += 200
        if offset >= pag["total"]:
            break
    t_libro = reloj.perf_counter() - t0
    assert len(vistos) == esperado_filas
    assert sum(vistos.values()) == d["cash_cents"]
    for mid, m in por_medio.items():
        assert por_metodo[mid] == m["net_cents"]  # summary == suma del libro por método

    # CSV
    t0 = reloj.perf_counter()
    c = await http.get(
        "/v1/cash/movements/export.csv",
        params={"from": DIA.isoformat(), "to": DIA.isoformat()},
        headers=cab,
    )
    t_csv = reloj.perf_counter() - t0
    assert c.status_code == 200, c.text[:300]
    filas = list(csv.reader(io.StringIO(c.content.decode("utf-8-sig"))))
    assert c.content.startswith(b"\xef\xbb\xbf")
    datos = filas[1:]
    if esperado_filas <= 10_000:
        assert c.headers["x-truncated"] == "false"
        assert len(datos) == esperado_filas
        assert sum(int(f[4]) for f in datos) == d["cash_cents"]
        assert sum(int(f[6]) for f in datos) == d["commissions_cents"]
        # importe_pesos coherente con centavos (M9)
        for f in datos[:50]:
            assert f[5] == f"{int(f[4]) // 100},{int(f[4]) % 100:02d}"
    else:
        assert c.headers["x-truncated"] == "true", c.headers
        assert len(datos) == 10_000
    # el CSV y el libro tienen el mismo orden: la primera página del libro == las primeras filas
    primera = (
        await http.get(
            "/v1/cash/movements",
            params={"from": DIA.isoformat(), "to": DIA.isoformat(), "limit": 200, "offset": 0},
            headers=cab,
        )
    ).json()["items"]
    assert [m["amount_cents"] for m in primera[:50]] == [int(f[4]) for f in datos[:50]]
    print(f"\nTIEMPOS n={n}: dia={t_dia:.2f}s libro({paginas} pág)={t_libro:.2f}s csv={t_csv:.2f}s")
    assert t_dia < 15 and t_csv < 15  # el runner de CI es ~2x más lento que un portátil


async def test_csv_inyeccion_de_formulas_y_escape(http, lav, pg_admin_engine):
    lv, cab = lav
    etiquetas = [
        '=HYPERLINK("http://x.invalid","y")',
        "+1+1",
        "-2",
        "@SUM(A1)",
        "\tTAB",
        'a,b "c"\nd',
    ]
    # (se cargan por SQL con el superusuario para no depender de validaciones de la etiqueta)
    jid = await _terminado(http, lv, cab)
    ahora = datetime.now(UTC)
    from sqlalchemy import text  # noqa: PLC0415

    for i, et in enumerate(etiquetas):
        async with pg_admin_engine.begin() as conn:
            nuevo = (
                await conn.execute(
                    text(
                        "INSERT INTO payment_methods (id, tenant_id, code, label, commission_bps, "
                        "for_income, for_expense, created_at, updated_at) "
                        "SELECT gen_random_uuid(), tenant_id, :c, :l, 0, true, false, now(), now() "
                        "FROM payment_methods WHERE id = :m RETURNING id"
                    ),
                    {"c": f"X{i}", "l": et, "m": lv.efectivo},
                )
            ).scalar_one()
        r = await http.post(
            f"/v1/jobs/{jid}/payments",
            json={"occurred_at": _iso(ahora), "payment_method_id": str(nuevo), "amount_cents": 100},
            headers={**cab, **_clave()},
        )
        assert r.status_code == 200, (et, r.text)
    hoy = datetime.now(CORDOBA).date().isoformat()
    c = await http.get(
        "/v1/cash/movements/export.csv", params={"from": hoy, "to": hoy}, headers=cab
    )
    assert c.status_code == 200
    filas = list(csv.reader(io.StringIO(c.content.decode("utf-8-sig"))))[1:]
    medios = sorted(f[1] for f in filas)
    peligrosas = [m for m in medios if m[:1] in ("=", "+", "-", "@", "\t", "\r")]
    assert peligrosas == [], f"etiquetas que Excel ejecutaría: {peligrosas}"
    assert len(filas) == len(etiquetas)
