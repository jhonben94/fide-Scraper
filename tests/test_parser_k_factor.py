"""El parser toma el K publicado por FIDE por modalidad (base del Elo en vivo del backend)."""

from src.parser import parse_players_xml

XML = b"""<playerslist>
<player>
<fideid>3700488</fideid>
<name>Bachmann, Axel</name>
<country>PAR</country>
<sex>M</sex>
<rating>2587</rating>
<games>0</games>
<k>10</k>
<rapid_rating>2615</rapid_rating>
<rapid_games>0</rapid_games>
<rapid_k>20</rapid_k>
<blitz_rating>2604</blitz_rating>
<blitz_games>0</blitz_games>
<blitz_k>20</blitz_k>
<birthday>1989</birthday>
<flag></flag>
</player>
<player>
<fideid>537001345</fideid>
<name>Sin K</name>
<country>PAR</country>
<rating>1462</rating>
</player>
</playerslist>"""


def test_parses_k_per_modality():
    players = {p["fideid"]: p for p in parse_players_xml(XML)}
    gm = players[3700488]
    assert gm["k_std"] == 10
    assert gm["k_rpd"] == 20
    assert gm["k_blz"] == 20
    assert players[537001345]["k_std"] is None
