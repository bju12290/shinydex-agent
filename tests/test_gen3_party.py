from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.games.gen3_party import Gen3PartyProfile, read_party_pokemon


class FakeEmulator:
    def __init__(self, values: dict[int, int]) -> None:
        self.values = values
        self.byte_values: dict[int, int] = {}
        for address, value in values.items():
            width = 4
            if value <= 0xFF:
                width = 1
            if address in {0x020242DA, 0x020242DC}:
                width = 2
            for offset, byte in enumerate(int(value).to_bytes(width, byteorder="little", signed=False)):
                self.byte_values[address + offset] = byte

    def read_u8(self, address: int) -> int:
        return self.values[address]

    def read_u16(self, address: int) -> int:
        return self.values[address]

    def read_u32(self, address: int) -> int:
        return self.values[address]

    def read_memory_range(self, memory_domain: str, address: int, length: int) -> bytes:
        base_address = 0x02000000 if memory_domain == "wram" else 0x03000000
        return bytes(self.byte_values.get(base_address + address + offset, 0) for offset in range(length))


class Gen3PartyTests(unittest.TestCase):
    def test_read_party_pokemon_and_shiny_formula(self) -> None:
        profile = Gen3PartyProfile(
            game_id="pokemon_firered_us",
            memory_domain="wram",
            memory_base_address=0x02000000,
            party_address=0x02024284,
            party_count_address=0x02024029,
        )
        base = profile.party_address
        values = {
            profile.party_count_address: 1,
            base: 0x00000000,
            base + 4: 0x00000000,
            base + 32: 4,
            base + 36: 12345,
            base + 40: 0,
            base + 44: 0,
            base + 48: 0,
            base + 52: 0,
            base + 56: 0,
            base + 60: 0,
            base + 64: 0,
            base + 68: 0,
            base + 72: 0,
            base + 76: 0,
            base + 84: 5,
            base + 86: 20,
            base + 88: 20,
        }

        mon = read_party_pokemon(FakeEmulator(values), profile, slot=1)

        self.assertEqual(mon.species, 4)
        self.assertEqual(mon.level, 5)
        self.assertTrue(mon.is_shiny)
