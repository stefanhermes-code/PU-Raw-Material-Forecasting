"""A province is not a market (v2.33)

`app/domain/origin.national` folds a sub-national label to its country, so a reading of
"Shandong, China" is stored as China. It found the country by looking for a country word in the
label, which means it never saw a label that names the place and nothing else.

Measured 14 December 2026 over every geography the store holds. Twenty-six distinct labels, and
exactly one of them is a bare sub-national place:

    Shandong   POLYETHER_POLYOL  CNY/MT  UNSPECIFIED  assessed   1 reading
               import_chemanalyst, 18 November 2026, 10,400

The identity it belongs to - the same nine match fields with China in place of Shandong - sits
beside it holding eight readings. So a province minted a market, which is the thing the fold was
written to stop, and the reading in it could never be joined by another.

What brought it up is the other end of the same change. The 3 December Price Monitor quotes
Covestro's December TDI opening guidance for Shanghai in its prose; `document_reader` rule 8 now
reads "Shanghai" out of that sentence rather than leaving the geography null and holding the price
back. A Shanghai that does not fold is a second Shandong, and the fix for one is the fix for both.

`SUB_NATIONAL_PLACES` now holds the 31 province-level divisions of mainland China. Hong Kong,
Macau and Taiwan are deliberately absent: they are separate customs territories, and the store
prices Taiwan as a market of its own with 422 readings in it.

The publisher exception is untouched. `ASSESSES_REGIONS_SEPARATELY` still keeps a region for a
publisher that prices more than one of them, which is why the store's East, North and South China
identities - 787 ICIS readings - are not in the list above and are not touched here.

Idempotent: a second run finds no bare sub-national place left.
"""
from alembic import op
import sqlalchemy as sa

revision = "0071_a_province_is_not_a_market"
down_revision = "0070_the_store_enforces_what_the_models_declare"
branch_labels = None
depends_on = None

# Written out rather than imported, as every migration in this chain writes its vocabulary out.
SUB_NATIONAL_PLACES = {place: "China" for place in (
    "anhui", "fujian", "gansu", "guangdong", "guizhou", "hainan", "hebei", "heilongjiang",
    "henan", "hubei", "hunan", "jiangsu", "jiangxi", "jilin", "liaoning", "qinghai",
    "shaanxi", "shandong", "shanxi", "sichuan", "yunnan", "zhejiang",
    "guangxi", "inner mongolia", "nei mongol", "ningxia", "tibet", "xizang", "xinjiang",
    "beijing", "chongqing", "shanghai", "tianjin",
    "linyi", "nanjing",
)}
SUB_NATIONAL_COUNTRIES = ("China",)
ASSESSES_REGIONS_SEPARATELY = ("icis_history",)

MATCH_FIELDS = ("product_family", "product_grade_or_chemistry", "origin", "destination",
                "market_geography", "commercial_basis", "packaging", "unit", "observation_type")
_CHILDREN = ("price_observation", "derived_value", "forecast_method_override",
             "forecast_method_selection", "governed_forecast_run", "model_fit_result")
_RECOMPUTED = ("market_reference_point",)


def _words(value):
    """The words of a label, upper-cased. The same split `app.domain.origin` uses."""
    return set("".join(character if character.isalnum() else " "
                       for character in str(value or "")).upper().split())


def _country_of(label):
    """The country a bare sub-national label belongs to, or None.

    A label that already names its country is left to the fold that was there before this
    migration: it is not a bare place, and relabelling it here would move nothing.
    """
    words = _words(label)
    if any(country.upper() in words for country in SUB_NATIONAL_COUNTRIES):
        return None
    countries = {country for place, country in SUB_NATIONAL_PLACES.items()
                 if _words(place) <= words}
    return countries.pop() if len(countries) == 1 else None


def _publishers_of(bind, identity_id):
    return {str(row[0]) for row in bind.execute(sa.text(
        "SELECT DISTINCT source_id FROM price_observation WHERE identity_id = :id"),
        {"id": identity_id}).all() if row[0]}


def upgrade():
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "market_identity" not in tables:
        return
    columns = ", ".join(("id", *MATCH_FIELDS))
    rows = bind.execute(sa.text(f"SELECT {columns} FROM market_identity")).mappings().all()
    folded, merged, kept = 0, 0, []
    for row in rows:
        country = _country_of(row["market_geography"])
        if not country:
            continue
        publishers = _publishers_of(bind, row["id"])
        if publishers & set(ASSESSES_REGIONS_SEPARATELY):
            kept.append(f'{row["market_geography"]} ({", ".join(sorted(publishers))})')
            continue
        where = " AND ".join(
            f"COALESCE({name},'') = COALESCE(:{name},'')"
            for name in MATCH_FIELDS if name != "market_geography")
        same = bind.execute(sa.text(
            f"SELECT id FROM market_identity WHERE market_geography = :country AND {where}"),
            {"country": country,
             **{name: row[name] for name in MATCH_FIELDS if name != "market_geography"}}).scalar()
        if same is None:
            bind.execute(sa.text(
                "UPDATE market_identity SET market_geography = :country WHERE id = :id"),
                {"country": country, "id": row["id"]})
            folded += 1
            continue
        for table in _CHILDREN:
            if table in tables:
                bind.execute(sa.text(
                    f"UPDATE {table} SET identity_id = :keep WHERE identity_id = :dead"),
                    {"keep": same, "dead": row["id"]})
        for table in _RECOMPUTED:
            if table in tables:
                bind.execute(sa.text(f"DELETE FROM {table} WHERE identity_id = :dead"),
                             {"dead": row["id"]})
        bind.execute(sa.text("DELETE FROM market_identity WHERE id = :dead"), {"dead": row["id"]})
        merged += 1
    print(f"0071: {folded} sub-national identities relabelled to their country, {merged} merged "
          f"into the country identity that already held the market; {len(kept)} left as places "
          f"because the publisher prices them separately {sorted(set(kept)) or ''}")


def downgrade():
    """Not reversible: which place each merged reading was filed under is not recoverable once it
    sits in the country's series."""
    return
