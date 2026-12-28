import importlib.util
import pickle
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DatabaseError

from slashbot.cogs.markov.cog import Markov
from slashbot.markov import (
    MarkovGeneratorType,
    MarkovTextGenerator,
    OnTheFly,
    clean,
    prepare_training_data,
    save_chain,
    train_chain,
)
from slashbot.settings import get_settings


def test_markov_generate(markov_model: MarkovTextGenerator) -> None:
    """Test that Markov generation works."""
    response = markov_model.generate_response()
    assert len(response) == 1
    response = markov_model.generate_response(2)
    assert len(response) == 2  # noqa: PLR2004 - expected count from the literal test inputs


CORPUS = [
    "the cat sat on the mat",
    "the dog ate the bone",
    "the cat ate the bone today",
    "a dog sat on the mat",
    "the cat chased the dog around the garden",
    "the dog chased the cat around the house",
]


@pytest.fixture
def chain_file(tmp_path: Path) -> Path:
    """Create a trained chain on disk."""
    chain = train_chain(CORPUS)
    assert chain is not None
    path = tmp_path / "chain.pickle"
    save_chain(chain, path)
    return path


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("hello there", "hello there"),
        ("", ""),
        ("   ", "   "),
        ("/command arg", ""),
        ("!bang", ""),
        ("hello @user", ""),
    ],
)
def test_clean(text: str, expected: str) -> None:
    """Check how message text is cleaned.

    Parameters
    ----------
    text : str
        Input message.
    expected : str
        Expected cleaned text.

    """
    assert clean(text) == expected


def test_prepare_training_data() -> None:
    """Join usable training messages."""
    data = ["hi there.", "what\nis this?", "/cmd", "no end", "@x y", ""]
    assert prepare_training_data(data) == "hi there.\nwhat\nis this?\nno end"


def test_prepare_training_data_empty() -> None:
    """Return empty text when all messages are filtered."""
    assert prepare_training_data(["", "/cmd"]) == ""


def test_grouped_training_preserves_each_message() -> None:
    """Keep embedded newlines and sentence boundaries inside each group."""
    messages = ["hello there. what\nis up?", "different person here", "/ignored"]
    assert prepare_training_data(messages, preserve_messages=True) == "hello there. what is up?\ndifferent person here"
    chain = train_chain(messages, state_size=1, preserve_messages=True)
    assert chain is not None
    assert chain.model[("what",)] == {"is": 1}
    assert chain.model[("there.",)] == {"what": 1}


def test_train_chain_no_data() -> None:
    """Skip training without usable messages."""
    assert train_chain(["", "/cmd", "@a"]) is None


def test_train_chain_state_size() -> None:
    """Respect the requested chain state size."""
    chain = train_chain(CORPUS, state_size=1)
    assert chain is not None
    assert chain.state_size == 1


def test_save_and_load_chain(chain_file: Path) -> None:
    """Load and use the saved chain without compiling by default.

    Parameters
    ----------
    chain_file : Path
        The file containing the original chain.

    """
    gen = MarkovTextGenerator(chain_file)
    assert gen.type == MarkovGeneratorType.ON_THE_FLY
    model = gen._model  # noqa: SLF001
    assert isinstance(model, OnTheFly)
    assert not model._model.chain.compiled  # noqa: SLF001
    assert len(gen.generate_response(3)) == 3  # noqa: PLR2004 - expected count from the literal test inputs


def test_on_the_fly_missing_file(tmp_path: Path) -> None:
    """Reject missing chain files.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory.

    """
    with pytest.raises(FileNotFoundError):
        OnTheFly(tmp_path / "missing.pickle")


def test_on_the_fly_seed_word(chain_file: Path) -> None:
    """Generate from an existing seed.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.

    """
    sentence = OnTheFly(chain_file).generate("cat")
    assert isinstance(sentence, str)
    assert sentence


def test_replace_chain_in_place(chain_file: Path) -> None:
    """Replace the active chain in place.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.

    """
    model = OnTheFly(chain_file)
    new_chain = train_chain(["zebras eat grass daily", "zebras drink water daily"])
    model.replace_chain(new_chain, compile_chain=False)
    assert model._model.chain is new_chain  # noqa: SLF001
    assert "zebras" in model.generate("zebras")


def test_update_extends_chain_and_saves(chain_file: Path) -> None:
    """Preserve old states when saving new training data.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.

    """
    model = OnTheFly(chain_file)
    count = model.update(["zebras eat grass daily", "zebras drink water daily", "/cmd", "@x y"])
    assert count == 2  # noqa: PLR2004 - expected count from the literal test inputs

    # backup of the old chain, and the saved chain contains the new words
    assert chain_file.with_name("chain.pickle.bak").exists()
    reloaded = OnTheFly(chain_file)
    assert reloaded.generate("zebras")
    with chain_file.open("rb") as f:
        saved = pickle.load(f)  # noqa: S301
    assert any("zebras" in state for state in saved.model)

    # old words are still known
    assert any("cat" in state for state in saved.model)


def test_update_nothing_to_learn(chain_file: Path) -> None:
    """Leave the chain untouched without usable data.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.

    """
    model = OnTheFly(chain_file)
    before = chain_file.read_bytes()
    assert model.update(["", "/cmd", "@x"]) == 0
    assert chain_file.read_bytes() == before
    assert not chain_file.with_name("chain.pickle.bak").exists()


@pytest.mark.parametrize("retain_uncompiled_chain", [True, False])
@pytest.mark.parametrize("compile_chain", [True, False])
def test_generator_update_chain(chain_file: Path, *, retain_uncompiled_chain: bool, compile_chain: bool) -> None:
    """Keep the chosen compilation mode through training and rebuilding.

    Parameters
    ----------
    chain_file : Path
        The file containing the original chain.
    retain_uncompiled_chain : bool
        Whether the generator keeps an uncompiled copy when compiling.
    compile_chain : bool
        Whether the generator compiles the chain.

    """
    gen = MarkovTextGenerator(chain_file, compile_chain=compile_chain, retain_uncompiled_chain=retain_uncompiled_chain)
    model = gen._model  # noqa: SLF001
    assert isinstance(model, OnTheFly)
    keeps_copy = compile_chain and retain_uncompiled_chain
    assert model._model.chain.compiled == compile_chain  # noqa: SLF001
    assert (model._uncompiled_chain is not None) == keeps_copy  # noqa: SLF001
    assert gen.update_chain(["zebras eat grass daily", "zebras drink water daily"]) == 2  # noqa: PLR2004 - expected count from the literal test inputs
    assert "zebras" in gen.generate_response(1, "zebras")[0]
    assert "cat" in gen.generate_response(1, "cat")[0]
    assert model._model.chain.compiled == compile_chain  # noqa: SLF001
    assert (model._uncompiled_chain is not None) == keeps_copy  # noqa: SLF001
    assert gen.rebuild_chain(CORPUS) == len(CORPUS)
    assert model._model.chain.compiled == compile_chain  # noqa: SLF001


def test_generator_update_chain_pregen_raises(markov_model: MarkovTextGenerator) -> None:
    """Reject updates to pregenerated sentences.

    Parameters
    ----------
    markov_model : MarkovTextGenerator
        Pregenerated model.

    """
    with pytest.raises(TypeError):
        markov_model.update_chain(["hello world"])


def test_generate_chain_script_rejects_text_file(tmp_path: Path) -> None:
    """The trainer accepts archive databases rather than text corpora."""
    corpus = tmp_path / "corpus.txt"
    corpus.write_text("\n".join(CORPUS))
    script = Path(__file__).resolve().parents[2] / "scripts/markov/generate_chain.py"
    spec = importlib.util.spec_from_file_location("generate_chain", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(DatabaseError):
        module.train(corpus, tmp_path, state_size=1)


# Cog ------------------------------------------------------------------------


def _fake_cog(generator: MarkovTextGenerator | None) -> SimpleNamespace:
    return SimpleNamespace(
        bot=SimpleNamespace(get_cog=lambda _name: None),
        markov_generator=generator,
        markov_training_sample={},
        log_info=lambda *_a, **_k: None,
        log_exception=lambda *_a, **_k: None,
    )


def _message(msg_id: int, content: str, *, bot: bool = False) -> SimpleNamespace:
    return SimpleNamespace(id=msg_id, clean_content=content, author=SimpleNamespace(bot=bot))


@pytest.fixture
def training_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable training for one test.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Temporary settings override.

    """
    monkeypatch.setattr(get_settings().markov, "enable_markov_training", True, raising=False)


def test_cog_update_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the configured daily training time.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Temporary settings override.

    """
    settings = get_settings().cogs.markov
    monkeypatch.setattr(settings, "update_hour", 8)
    monkeypatch.setattr(settings, "update_minute", 42)
    cog = Markov(SimpleNamespace(db=None, markov_generator=None))
    (update_time,) = cog.markov_chain_update_loop.time
    assert (update_time.hour, update_time.minute) == (8, 42)


@pytest.mark.asyncio
async def test_cog_listener_records_messages(training_enabled: None) -> None:  # noqa: ARG001
    """Collect incoming messages for training.

    Parameters
    ----------
    training_enabled : None
        Fixture enabling training.

    """
    cog = _fake_cog(None)
    listener = Markov.add_message_to_markov_training_sample
    await listener(cog, _message(1, "hello world"))
    await listener(cog, _message(2, "i am a bot", bot=True))
    assert cog.markov_training_sample == {1: "hello world"}


@pytest.mark.asyncio
async def test_cog_update_loop_trains_and_clears(chain_file: Path, training_enabled: None) -> None:  # noqa: ARG001
    """Remove successfully trained samples.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.
    training_enabled : None
        Fixture enabling training.

    """
    gen = MarkovTextGenerator(chain_file)
    cog = _fake_cog(gen)
    cog.markov_training_sample = {1: "zebras eat grass daily", 2: "zebras drink water daily", 3: "/cmd"}
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {}
    assert gen.generate_response(1, "zebras")
    with chain_file.open("rb") as f:
        assert any("zebras" in state for state in pickle.load(f).model)  # noqa: S301


@pytest.mark.asyncio
async def test_cog_update_loop_rebuilds_grouped_chain(
    chain_file: Path,
    training_enabled: None,  # noqa: ARG001 - enable training via fixture
    tmp_path: Path,
) -> None:
    """Rebuild groups from the archive so deletions are reflected."""
    from slashbot.cogs.message_archive.cog import MessageStore

    store = MessageStore(tmp_path / "messages.db")
    await store.init()
    try:
        await store.upsert(1, "zebras eat grass", author_id=1, channel_id=1)
        await store.upsert(2, "zebras drink water", author_id=1, channel_id=1)
        cog = _fake_cog(MarkovTextGenerator(chain_file))
        cog.bot.get_cog = lambda _name: SimpleNamespace(store=store)
        cog.markov_training_sample = {1: "zebras eat grass", 2: "zebras drink water"}
        await Markov.markov_chain_update_loop.coro(cog)
        grouped_file = chain_file.with_name("chain_grouped.pickle")
        with grouped_file.open("rb") as file:
            grouped = pickle.load(file)  # noqa: S301
        assert grouped.model[("eat", "grass.")] == {"zebras": 1}
        with chain_file.open("rb") as file:
            regular = pickle.load(file)  # noqa: S301
        assert ("eat", "grass.") not in regular.model

        await store.delete(1)
        await Markov.markov_chain_update_loop.coro(cog)
        with grouped_file.open("rb") as file:
            grouped = pickle.load(file)  # noqa: S301
        assert ("eat", "grass.") not in grouped.model
        with chain_file.open("rb") as file:
            regular = pickle.load(file)  # noqa: S301
        assert ("zebras", "eat") not in regular.model
        assert ("zebras", "drink") in regular.model
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_grouped_training_failure_does_not_block_regular_training(
    chain_file: Path,
    training_enabled: None,  # noqa: ARG001 - enable training via fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure rebuilding the grouped chain does not discard regular training."""
    generator = MarkovTextGenerator(chain_file)
    cog = _fake_cog(generator)
    cog.markov_training_sample = {1: "zebras eat grass daily"}

    async def grouped_messages() -> list[str]:
        return ["a grouped message"]

    async def messages() -> list[str]:
        return ["zebras eat grass daily"]

    def fail(_messages: list[str]) -> int:
        msg = "disk error"
        raise OSError(msg)

    monkeypatch.setattr(generator, "rebuild_grouped_chain", fail)
    cog.bot.get_cog = lambda _name: SimpleNamespace(
        store=SimpleNamespace(messages=messages, grouped_messages=grouped_messages)
    )
    errors = []
    cog.log_exception = errors.append
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {}
    assert errors == ["Failed to rebuild the grouped Markov chain"]
    with chain_file.open("rb") as file:
        assert any("zebras" in state for state in pickle.load(file).model)  # noqa: S301


@pytest.mark.asyncio
async def test_cog_update_loop_failure_keeps_samples(training_enabled: None) -> None:  # noqa: ARG001
    """Retain samples when training fails.

    Parameters
    ----------
    training_enabled : None
        Fixture enabling training.

    """
    gen = SimpleNamespace(
        type=MarkovGeneratorType.ON_THE_FLY, update_chain=lambda _s: (_ for _ in ()).throw(OSError("disk"))
    )
    cog = _fake_cog(gen)
    cog.markov_training_sample = {1: "hello world"}
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {1: "hello world"}


@pytest.mark.asyncio
async def test_cog_update_loop_keeps_messages_received_during_training(training_enabled: None) -> None:  # noqa: ARG001
    """Keep messages added or changed while training is in progress."""
    cog = _fake_cog(None)
    cog.markov_training_sample = {1: "old", 2: "unchanged"}

    def update_chain(_sentences: list[str]) -> int:
        cog.markov_training_sample[1] = "edited"
        cog.markov_training_sample[3] = "new"
        return 2

    cog.markov_generator = SimpleNamespace(type=MarkovGeneratorType.ON_THE_FLY, update_chain=update_chain)
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {1: "edited", 3: "new"}


@pytest.mark.asyncio
async def test_cog_update_loop_no_generator(training_enabled: None) -> None:  # noqa: ARG001
    """Skip updates without a generator.

    Parameters
    ----------
    training_enabled : None
        Fixture enabling training.

    """
    cog = _fake_cog(None)
    cog.markov_training_sample = {1: "hello world"}
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {1: "hello world"}


def test_cog_generate_sentences(chain_file: Path) -> None:
    """Generate the requested number of sentences.

    Parameters
    ----------
    chain_file : Path
        Temporary Markov chain.

    """
    assert Markov.generate_sentences(_fake_cog(None)) == []
    cog = _fake_cog(MarkovTextGenerator(chain_file))
    assert len(Markov.generate_sentences(cog, "cat", 2)) == 2  # noqa: PLR2004


def _fake_inter() -> SimpleNamespace:
    async def _async(*_a: object, **_k: object) -> None:
        return None

    calls = []

    async def send_message(content: str, **_k: object) -> None:
        calls.append(("send", content))

    async def edit_original_message(content: str) -> None:
        calls.append(("edit", content))

    return SimpleNamespace(
        response=SimpleNamespace(send_message=send_message, defer=_async),
        edit_original_message=edit_original_message,
        calls=calls,
    )


@pytest.mark.asyncio
async def test_cog_command_rejects_multi_word_seed(chain_file: Path) -> None:
    """A seed word with spaces is rejected."""
    inter = _fake_inter()
    cog = _fake_cog(MarkovTextGenerator(chain_file))
    await Markov.markov_sentence.callback(cog, inter, "two words")
    assert inter.calls == [("send", "The seed word must be a single word.")]


@pytest.mark.asyncio
async def test_cog_command_no_chain() -> None:
    """The command reports when there is no chain."""
    inter = _fake_inter()
    await Markov.markov_sentence.callback(_fake_cog(None), inter, None)
    assert inter.calls[0][0] == "send"


@pytest.mark.asyncio
async def test_cog_command_generates_error_for_missing_data(tmp_path: Path) -> None:
    """Reply with the generated error when the Markov data file is missing.

    Parameters
    ----------
    tmp_path : Path
        A temporary directory without a Markov chain.

    """
    generator = MarkovTextGenerator(tmp_path / "missing.pickle", allow_missing=True)
    cog = Markov(SimpleNamespace(db=None, markov_generator=generator))
    inter = _fake_inter()

    await Markov.markov_sentence.callback(cog, inter, "cat")

    assert inter.calls == [("edit", "Markov generation is unavailable because the Markov data file is missing.")]


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", [None, "cat", " cat "])
async def test_cog_command_generates(chain_file: Path, seed: str | None) -> None:
    """The command responds with a generated sentence."""
    inter = _fake_inter()
    cog = _fake_cog(MarkovTextGenerator(chain_file))
    cog.generate_sentences = lambda s, a: Markov.generate_sentences(cog, s, a)
    await Markov.markov_sentence.callback(cog, inter, seed)
    assert len(inter.calls) == 1
    assert inter.calls[0][0] == "edit"
    assert inter.calls[0][1]


def _chat_message(content: str, *, bot: bool = False) -> SimpleNamespace:
    sent: list[str] = []

    async def send(text: str) -> None:
        sent.append(text)

    @asynccontextmanager
    async def typing():  # noqa: ANN202
        yield

    return SimpleNamespace(
        content=content,
        author=SimpleNamespace(bot=bot),
        channel=SimpleNamespace(send=send, typing=typing),
        sent=sent,
    )


def _generating_cog(chain_file: Path) -> SimpleNamespace:
    cog = _fake_cog(MarkovTextGenerator(chain_file))
    cog.generate_sentences = lambda s, a: Markov.generate_sentences(cog, s, a)
    return cog


@pytest.mark.asyncio
async def test_seed_listener_responds(chain_file: Path) -> None:
    """A "?word" message gets a sentence using the word as the seed."""
    cog = _generating_cog(chain_file)
    seeds = []
    original = cog.generate_sentences
    cog.generate_sentences = lambda s, a: (seeds.append(s), original(s, a))[1]
    message = _chat_message("?cat and more")
    await Markov.respond_to_seed_word_message(cog, message)
    assert seeds == ["cat"]
    assert len(message.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["hello", "what? no", "?", "  ", "", "???", "?!!!", "?…", "?___"])
async def test_seed_listener_ignores_non_seed(chain_file: Path, content: str) -> None:
    """Messages not starting with "?word" are ignored."""
    seeds = []
    cog = _generating_cog(chain_file)
    cog.generate_sentences = lambda seed, _: (seeds.append(seed), ["generated"])[1]
    message = _chat_message(content)
    await Markov.respond_to_seed_word_message(cog, message)
    assert message.sent == []
    assert seeds == []


@pytest.mark.asyncio
async def test_listeners_ignore_bots(chain_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither listener acts on bot messages."""
    monkeypatch.setattr("slashbot.cogs.markov.cog.random", SimpleNamespace(random=lambda: 0.0))
    cog = _generating_cog(chain_file)
    for listener, content in [(Markov.respond_to_seed_word_message, "?cat"), (Markov.respond_randomly, "hello")]:
        message = _chat_message(content, bot=True)
        await listener(cog, message)
        assert message.sent == []


@pytest.mark.asyncio
async def test_random_listener_chance(chain_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The random listener only responds when the roll succeeds."""
    cog = _generating_cog(chain_file)
    monkeypatch.setattr("slashbot.cogs.markov.cog.random", SimpleNamespace(random=lambda: 0.9))
    message = _chat_message("hello")
    await Markov.respond_randomly(cog, message)
    assert message.sent == []

    monkeypatch.setattr("slashbot.cogs.markov.cog.random", SimpleNamespace(random=lambda: 0.0))
    await Markov.respond_randomly(cog, message)
    assert len(message.sent) == 1


@pytest.mark.asyncio
async def test_random_listener_skips_seed_messages_and_no_chain(
    chain_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seed messages and a missing chain never trigger a random response."""
    monkeypatch.setattr("slashbot.cogs.markov.cog.random", SimpleNamespace(random=lambda: 0.0))
    message = _chat_message("?cat")
    await Markov.respond_randomly(_generating_cog(chain_file), message)
    message2 = _chat_message("hello")
    await Markov.respond_randomly(_fake_cog(None), message2)
    assert message.sent == message2.sent == []


def test_markov_cog_settings() -> None:
    """The configured settings are valid."""
    settings = get_settings().cogs.markov
    assert 0.0 <= settings.random_response_chance <= 1.0
    assert 0 <= settings.update_hour <= 23  # noqa: PLR2004


@pytest.mark.asyncio
async def test_cog_update_loop_pregen_does_nothing(
    training_enabled: None,  # noqa: ARG001
    markov_model: MarkovTextGenerator,
) -> None:
    """A pregenerated generator cannot be trained, so samples are left alone."""
    cog = _fake_cog(markov_model)
    cog.markov_training_sample = {1: "hello world"}
    await Markov.markov_chain_update_loop.coro(cog)
    assert cog.markov_training_sample == {1: "hello world"}
