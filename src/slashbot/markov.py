"""Markov text generator.

This module contains a class for text generation using a trained Markov Chain.
"""

import copy
import json
import pickle
import random
import re
import shutil
import string
from enum import Enum, auto
from pathlib import Path
from textwrap import shorten
from typing import Any

import markovify

from slashbot.logger import Logger


def clean(text: str) -> str:
    """Clean up a sentence ready for training.

    Parameters
    ----------
    text : str
        Text to be cleaned up for training.

    Returns
    -------
    str
        The cleaned up text. This is an empty string if the text should not be
        learned, i.e. it is empty, looks like a command, or contains a mention.

    """
    if not text or text[0] in string.punctuation or "@" in text:
        return ""
    return text


def prepare_training_data(input_data: list[str], *, preserve_messages: bool = False) -> str:
    """Prepare the input data for training.

    Parameters
    ----------
    input_data : list[str]
        A list of strings to train the model on.
    preserve_messages : bool
        Treat each input string as one message, including embedded newlines.

    Returns
    -------
    str
        The cleaned up text ready for training.

    """
    cleaned = [text for sentence in input_data if (text := clean(sentence))]
    if preserve_messages:
        cleaned = [re.sub(r"\s*\n\s*", " ", text) for text in cleaned]
    return "\n".join(cleaned)


def train_chain(
    input_data: list[str], *, state_size: int = 2, preserve_messages: bool = False
) -> markovify.Chain | None:
    """Train a new Markov chain.

    Parameters
    ----------
    input_data : list[str]
        The sentences to train the chain on.
    state_size : int
        The state size of the chain. By default, 2.
    preserve_messages : bool
        Treat each input string as one message, including embedded newlines.

    Returns
    -------
    markovify.Chain | None
        The trained chain, or None if there was no usable training data.

    """
    training_data = prepare_training_data(input_data, preserve_messages=preserve_messages)
    if not training_data:
        return None
    return markovify.NewlineText(training_data, state_size=state_size).chain


def save_chain(chain: markovify.Chain, output_file: Path) -> None:
    """Pickle a chain to disk.

    Parameters
    ----------
    chain : markovify.Chain
        The chain to save.
    output_file : Path
        The file to write the chain to.

    """
    with output_file.open("wb") as file_out:
        pickle.dump(chain, file_out)


class MarkovGeneratorType(Enum):
    """Enumerator for different type of Markov generator.

    The MarkovTextGenerator can either used a pre-generated json file of seed
    words and sentences, or use a Markovify Text class to generate on-the-fly
    responses.
    """

    UNKNOWN = auto()
    PREGEN = auto()
    ON_THE_FLY = auto()


class Pregen(Logger):
    """Markov generation using pre-generated sentences."""

    def __init__(self, markov_data: Path) -> None:
        """Initialise the class.

        Parameters
        ----------
        markov_data : Path
            The file path to the .json file containing seed words and sentences.

        """
        super().__init__()

        if not markov_data.exists():
            exc_msg = f"Unable to open {markov_data}. Does it exist?"
            raise FileNotFoundError(exc_msg)

        with markov_data.open("r") as file_in:
            self.model = json.load(file_in)

    def generate(self, seed_word: str | None = None) -> str:
        """Generate a sentence, optionally containing a given seed word.

        Parameters
        ----------
        seed_word : str | None
            An optional seed word to include in the generated sentence.

        Returns
        -------
        str
            The generated sentence.

        """
        seed = seed_word if seed_word else "?random"

        if seed not in self.model:
            seed = "?random"

        return random.choice(self.model.get(seed))


class OnTheFly(Logger):
    """On-the-fly markov sentence generation."""

    def __init__(
        self,
        markov_data: Path,
        *,
        state_size: int = 2,
        attempts: int = 5,
        compile_chain: bool = False,
        retain_uncompiled_chain: bool = True,
    ) -> None:
        """Initialise the class.

        Parameters
        ----------
        markov_data : Path
            The file path to the .chain or .pickle file containing the Markovify
            markov chain.
        state_size : int
            The state size of the Markov chain, by default 2. This controls the
            number of words which the probability of the next generated word
            depends on. For example, a state size of 2 uses two words. A state
            size of 1 will only use the last word and create very interesting
            sentences.
        attempts : int
            The number of attempts to try and generate a sentence containing
            the seed word.
        compile_chain : bool
            Compile the chain for generation. Defaults to False.
        retain_uncompiled_chain : bool
            Keep a training copy in memory when compiling. Otherwise, incremental
            updates to a compiled model read the saved chain when needed.

        """
        super().__init__()
        if not isinstance(state_size, int) or state_size < 1:
            exc_msg = "state_size should be a non-negative and non-zero integer"
            raise TypeError(exc_msg)

        if not markov_data.exists():
            exc_msg = f"Unable to open {markov_data}. Does it exist?"
            raise FileNotFoundError(exc_msg)

        self._markov_data = markov_data
        self._state_size = state_size
        self._attempts = attempts
        self._compile_chain = compile_chain
        self._retain_uncompiled_chain = retain_uncompiled_chain
        self._uncompiled_chain: markovify.Chain | None = None

        self._model = markovify.Text(
            "This is an empty model. You need at least two sentences, I think.",
            state_size=self._state_size,
        )

        self.replace_chain(self._read_chain())

    def _read_chain(self) -> markovify.Chain:
        """Read the saved model from disk.

        Returns
        -------
        markovify.Chain
            The saved chain.

        """
        with self._markov_data.open("rb") as file_in:
            return pickle.load(file_in)  # noqa: S301

    def replace_chain(self, chain: markovify.Chain, *, compile_chain: bool | None = None) -> None:
        """Replace the chain of the model in-place.

        Parameters
        ----------
        chain : markovify.Chain
            The new chain to use for sentence generation.
        compile_chain : bool | None
            Override the generator's compilation setting for this replacement.
            None uses the generator setting.

        """
        self._model.chain = chain
        self._uncompiled_chain = None
        should_compile = self._compile_chain if compile_chain is None else compile_chain
        if should_compile and not chain.compiled:
            if self._retain_uncompiled_chain:
                self._uncompiled_chain = copy.deepcopy(chain)
            self._model = self._model.compile()

    def update(self, new_sentences: list[str]) -> int:
        """Update the chain with new sentences and save it to disk.

        The existing chain is combined with a chain trained on the new
        sentences, and the model's chain is replaced in-place. Read the saved
        chain when the active chain is compiled and there is no training copy.

        Parameters
        ----------
        new_sentences : list[str]
            The new sentences to train on.

        Returns
        -------
        int
            The number of sentences used for training, which is zero if the
            chain was not updated.

        """
        usable = [sentence for sentence in new_sentences if clean(sentence)]
        new_chain = train_chain(usable, state_size=self._state_size)
        if new_chain is None:
            self.log_info("No sentences to update chain with")
            return 0

        shutil.copy2(self._markov_data, self._markov_data.with_name(self._markov_data.name + ".bak"))
        current_chain = self._model.chain
        if current_chain.compiled:
            current_chain = self._uncompiled_chain or self._read_chain()
        combined = markovify.combine([current_chain, new_chain])
        del current_chain
        save_chain(combined, self._markov_data)
        self.replace_chain(combined)
        self.log_info("Markov chain %s updated with %d new sentences", self._markov_data, len(usable))
        return len(usable)

    def rebuild_grouped(self, messages: list[str]) -> int:
        """Rebuild the grouped-message chain from the current archive."""
        usable = [message for message in messages if clean(message)]
        chain = train_chain(usable, state_size=self._state_size, preserve_messages=True)
        if chain is None:
            self.log_info("No grouped messages to train the chain with")
            return 0
        output_file = self._markov_data.with_name(f"{self._markov_data.stem}_grouped{self._markov_data.suffix}")
        save_chain(chain, output_file)
        self.log_info("Grouped Markov chain %s rebuilt with %d messages", output_file, len(usable))
        return len(usable)

    def rebuild(self, messages: list[str]) -> int:
        """Rebuild the active chain from the current individual-message archive."""
        usable = [message for message in messages if clean(message)]
        chain = train_chain(usable, state_size=self._state_size)
        if chain is None:
            self.log_info("No archived messages to train the chain with")
            return 0
        shutil.copy2(self._markov_data, self._markov_data.with_name(self._markov_data.name + ".bak"))
        save_chain(chain, self._markov_data)
        self.replace_chain(chain)
        self.log_info("Markov chain %s rebuilt with %d messages", self._markov_data, len(usable))
        return len(usable)

    def generate(self, seed_word: str | None) -> str:
        """Generate a sentence, optionally containing a given seed word.

        Parameters
        ----------
        seed_word : str | None
            An optional seed word to include in the generated sentence.

        Returns
        -------
        str
            The generated sentence.

        """
        attempts = self._attempts if seed_word else 1
        sentence = "My Markov Chain is not working :-("

        for _ in range(attempts):
            if seed_word:
                try:
                    sentence = self._model.make_sentence_that_contains(seed_word)
                except (IndexError, KeyError, markovify.text.ParamError):
                    sentence = self._model.make_sentence()
                if not sentence:
                    sentence = "My Markov Chain is not working :-("
                if seed_word in sentence:
                    break
            else:
                sentence = self._model.make_sentence()

        if not sentence:
            sentence = "My Markov Chain is not working :-("

        return shorten(sentence.strip(), 1024)


class MarkovTextGenerator(Logger):
    """Generate text using a pre-trained Markov chain.

    The MarkovTextGenerator can either used a pre-generated json file of seed
    words and sentences, or use a Markovify Text class to generate on-the-fly
    responses.
    """

    def __init__(
        self,
        markov_data: Path,
        *,
        compile_chain: bool = False,
        retain_uncompiled_chain: bool = True,
        allow_missing: bool = False,
        **kwargs: dict[Any, Any],
    ) -> None:
        """Initialise the generator with the selected Markov data.

        Parameters
        ----------
        markov_data : Path
            A file path to a file containing markov chain data to load.
        compile_chain : bool
            Compile the on-the-fly chain for generation. Defaults to False.
        retain_uncompiled_chain : bool
            Keep a training copy in memory when compiling an on-the-fly chain.
        allow_missing : bool
            Generate an error message if the data file is missing.
        kwargs : dict[Any, Any]
            Additional keyword arguments to pass.

        Raises
        ------
        FileNotFoundError
            If the data file is missing and allow_missing is False.
        TypeError
            If the data file extension is unsupported.

        """
        super().__init__(*kwargs, prepend_msg="[MarkovTextGenerator]")

        if markov_data.suffix not in [".json", ".chain", ".pickle"]:
            exc_msg = f"Unable to open {markov_data.suffix} file for Markov data. Expected .json, .chain or .pickle."
            raise TypeError(exc_msg)

        self.type = MarkovGeneratorType.UNKNOWN
        self._model: Pregen | OnTheFly | None
        try:
            self._model = self._load_markov_data(
                markov_data, compile_chain=compile_chain, retain_uncompiled_chain=retain_uncompiled_chain
            )
        except FileNotFoundError:
            if not allow_missing:
                raise
            self._model = None
            self.log_warning("Markov data file is missing: %s", markov_data)
            return
        self.type = MarkovGeneratorType.ON_THE_FLY if isinstance(self._model, OnTheFly) else MarkovGeneratorType.PREGEN
        self.log_info("MarkovTextGenerator type %s loaded using %s", self.type, markov_data.resolve())

    # Private API --------------------------------------------------------------

    def _load_markov_bank(self, markov_data: Path) -> Pregen:
        return Pregen(markov_data)

    def _load_markov_data(
        self, markov_data: Path, *, compile_chain: bool, retain_uncompiled_chain: bool
    ) -> Pregen | OnTheFly:
        """Load a model based on the file extension.

        Parameters
        ----------
        markov_data : Path
            The file containing the Markov data.
        compile_chain : bool
            Compile the on-the-fly chain for generation.
        retain_uncompiled_chain : bool
            Keep a training copy in memory when compiling an on-the-fly chain.

        Returns
        -------
        Pregen | OnTheFly
            The model used to generate replies.

        """
        return (
            self._load_markov_bank(markov_data)
            if markov_data.suffix == ".json"
            else OnTheFly(markov_data, compile_chain=compile_chain, retain_uncompiled_chain=retain_uncompiled_chain)
        )

    # Public API ---------------------------------------------------------------

    def update_chain(self, new_sentences: list[str]) -> int:
        """Update the on-the-fly chain with new sentences.

        Parameters
        ----------
        new_sentences : list[str]
            The sentences to train on.

        Returns
        -------
        int
            The number of sentences trained on.

        """
        if not isinstance(self._model, OnTheFly):
            exc_msg = "Only on-the-fly Markov chains can be updated"
            raise TypeError(exc_msg)
        return self._model.update(new_sentences)

    def rebuild_grouped_chain(self, messages: list[str]) -> int:
        """Rebuild the grouped-message chain alongside the on-the-fly chain."""
        if not isinstance(self._model, OnTheFly):
            exc_msg = "Only on-the-fly Markov chains can be updated"
            raise TypeError(exc_msg)
        return self._model.rebuild_grouped(messages)

    def rebuild_chain(self, messages: list[str]) -> int:
        """Rebuild the on-the-fly chain from individual archived messages."""
        if not isinstance(self._model, OnTheFly):
            exc_msg = "Only on-the-fly Markov chains can be updated"
            raise TypeError(exc_msg)
        return self._model.rebuild(messages)

    def generate_response(self, amount: int = 1, seed_word: str | None = None) -> list[str]:
        """Generate sentences or report that the Markov data is missing.

        Parameters
        ----------
        amount : int
            The number of sentences to generate. By default one sentence is
            generated.
        seed_word : str | None
            An optional seed word to include in the generated response.

        Returns
        -------
        list[str]
            The generated sentences, or an error message for each requested sentence if the data file is missing.

        """
        if self._model is None:
            return ["Markov generation is unavailable because the Markov data file is missing."] * amount
        return [self._model.generate(seed_word) for _ in range(amount)]
