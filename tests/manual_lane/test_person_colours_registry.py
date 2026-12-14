"""The channel's own registry of guests' colours (assets/manual_lane/person_colours.v1.json; the channel's request).  Private: the public export strips the registry and this file with it."""

from __future__ import annotations

from src.autoslice.manual_lane import person_colours


def _lab(hex_colour):
    """CIE L*a*b* (D65) of an sRGB colour."""
    def lin(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(int(hex_colour[i:i + 2], 16)) for i in (1, 3, 5))
    xyz = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047, 0.2126 * r + 0.7152 * g + 0.0722 * b, \
        (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
    f = [t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in xyz]
    return 116 * f[1] - 16, 500 * (f[0] - f[1]), 200 * (f[1] - f[2])


def test_the_registry_gives_every_colour_a_source_and_keeps_two_guests_of_one_room_apart():
    known = person_colours.people()
    assert {"李豆沙", "礼墨Sumi", "安晚awa"} <= set(known)
    assert all(row.get("sources") and row.get("fetched_at") for row in known.values())
    assert known["李豆沙"]["outline"] == "#0F52BA"            # the channel's own host style, Sapphire
    guest = person_colours.channel_guest_style()
    for name in known:                                          # every outline reads under the white text
        assert person_colours.guest_style(name, guest, known) is not None
    # the people of one call and the guest style of the lines not named stay apart (CIE76 distance; 2.3 is "just
    # noticeable", ~30 two different colours at a glance)
    generic = "#" + "".join(reversed([guest.split(",")[4][4:][i:i + 2] for i in (0, 2, 4)]))
    colours = {**{n: str(known[n]["outline"]) for n in known}, "通用嘉宾": generic}
    for a in colours:
        for b in colours:
            if a < b:
                assert sum((x - y) ** 2 for x, y in zip(_lab(colours[a]), _lab(colours[b]))) ** 0.5 >= 25, (a, b)
