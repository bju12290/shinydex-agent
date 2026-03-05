from __future__ import annotations

from dataclasses import dataclass

from shinydex_agent.emulator.base import EmulatorAdapter


PARTY_MON_SIZE = 100


@dataclass(frozen=True, slots=True)
class Gen3PartyProfile:
    game_id: str
    memory_domain: str
    memory_base_address: int
    party_address: int
    party_count_address: int


@dataclass(frozen=True, slots=True)
class Gen3PartyPokemon:
    slot: int
    species: int
    personality: int
    ot_id: int
    shiny_value: int
    is_shiny: bool
    level: int
    hp: int
    max_hp: int


GEN3_PARTY_PROFILES: dict[str, Gen3PartyProfile] = {
    "pokemon_firered_us": Gen3PartyProfile(
        game_id="pokemon_firered_us",
        memory_domain="wram",
        memory_base_address=0x02000000,
        party_address=0x02024284,
        party_count_address=0x02024029,
    ),
    "pokemon_leafgreen_us": Gen3PartyProfile(
        game_id="pokemon_leafgreen_us",
        memory_domain="wram",
        memory_base_address=0x02000000,
        party_address=0x02024284,
        party_count_address=0x02024029,
    ),
    "pokemon_emerald_us": Gen3PartyProfile(
        game_id="pokemon_emerald_us",
        memory_domain="wram",
        memory_base_address=0x02000000,
        party_address=0x020244EC,
        party_count_address=0x020244E9,
    ),
    "pokemon_ruby_us": Gen3PartyProfile(
        game_id="pokemon_ruby_us",
        memory_domain="iwram",
        memory_base_address=0x03000000,
        party_address=0x03004360,
        party_count_address=0x03004350,
    ),
    "pokemon_sapphire_us": Gen3PartyProfile(
        game_id="pokemon_sapphire_us",
        memory_domain="iwram",
        memory_base_address=0x03000000,
        party_address=0x03004360,
        party_count_address=0x03004350,
    ),
}


def _read_le_u16(buffer: bytes, offset: int) -> int:
    return int.from_bytes(buffer[offset : offset + 2], byteorder="little")


def _read_le_u32(buffer: bytes, offset: int) -> int:
    return int.from_bytes(buffer[offset : offset + 4], byteorder="little")


def get_party_profile(game_id: str) -> Gen3PartyProfile:
    try:
        return GEN3_PARTY_PROFILES[game_id]
    except KeyError as exc:
        supported = ", ".join(sorted(GEN3_PARTY_PROFILES))
        raise ValueError(f"Unsupported Gen 3 party profile for {game_id}. Supported: {supported}") from exc


def read_party_count(emulator: EmulatorAdapter, profile: Gen3PartyProfile) -> int:
    offset = profile.party_count_address - profile.memory_base_address
    return emulator.read_memory_range(profile.memory_domain, offset, 1)[0]


def read_party_pokemon(
    emulator: EmulatorAdapter,
    profile: Gen3PartyProfile,
    *,
    slot: int,
) -> Gen3PartyPokemon:
    if slot < 1:
        raise ValueError("Party slot is 1-based and must be >= 1.")

    party_count = read_party_count(emulator, profile)
    if party_count < slot:
        raise ValueError(f"Party slot {slot} is unavailable; current party count is {party_count}.")

    address = profile.party_address + (slot - 1) * PARTY_MON_SIZE
    offset = address - profile.memory_base_address
    mon_data = emulator.read_memory_range(profile.memory_domain, offset, PARTY_MON_SIZE)
    personality = _read_le_u32(mon_data, 0)
    ot_id = _read_le_u32(mon_data, 4)
    key = personality ^ ot_id
    substruct_selector = (
        (0, 1, 2, 3),
        (0, 1, 3, 2),
        (0, 2, 1, 3),
        (0, 3, 1, 2),
        (0, 2, 3, 1),
        (0, 3, 2, 1),
        (1, 0, 2, 3),
        (1, 0, 3, 2),
        (2, 0, 1, 3),
        (3, 0, 1, 2),
        (2, 0, 3, 1),
        (3, 0, 2, 1),
        (1, 2, 0, 3),
        (1, 3, 0, 2),
        (2, 1, 0, 3),
        (3, 1, 0, 2),
        (2, 3, 0, 1),
        (3, 2, 0, 1),
        (1, 2, 3, 0),
        (1, 3, 2, 0),
        (2, 1, 3, 0),
        (3, 1, 2, 0),
        (2, 3, 1, 0),
        (3, 2, 1, 0),
    )
    order = substruct_selector[personality % 24]
    substruct_words: list[int] = []
    for substruct_index in order:
        for word_offset in range(3):
            word_offset_bytes = 32 + substruct_index * 12 + word_offset * 4
            substruct_words.append(_read_le_u32(mon_data, word_offset_bytes) ^ key)

    ss0 = substruct_words[0:3]
    species = ss0[0] & 0xFFFF
    trainer_id = ot_id & 0xFFFF
    secret_id = (ot_id >> 16) & 0xFFFF
    shiny_value = (personality & 0xFFFF) ^ (personality >> 16) ^ trainer_id ^ secret_id

    return Gen3PartyPokemon(
        slot=slot,
        species=species,
        personality=personality,
        ot_id=ot_id,
        shiny_value=shiny_value,
        is_shiny=shiny_value < 8,
        level=mon_data[84],
        hp=_read_le_u16(mon_data, 86),
        max_hp=_read_le_u16(mon_data, 88),
    )
