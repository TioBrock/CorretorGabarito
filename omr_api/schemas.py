"""Modelos Pydantic e validação dos corpos da API."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StudentInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    series: str | None = Field(default=None, min_length=1, max_length=40)
    call_number: int = Field(ge=0, le=99)
    registration: str | None = Field(default=None, max_length=80)


class ClassInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    series: str | None = Field(default=None, max_length=40)
    students: list[StudentInput] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def unique_call_numbers(self) -> "ClassInput":
        numbers = [student.call_number for student in self.students]
        if len(numbers) != len(set(numbers)):
            raise ValueError("A turma não pode ter números de chamada repetidos.")
        return self


class ExamInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=120)
    questions: int = Field(ge=1, le=100)
    choices: int = Field(ge=2, le=5)
    answer_key: list[str | None] = Field(min_length=1, max_length=100)
    weights: list[float] | None = None
    annulled_policy: str = Field(default="credit", pattern="^(credit|exclude)$")

    @model_validator(mode="after")
    def validate_key_and_weights(self) -> "ExamInput":
        if len(self.answer_key) != self.questions:
            raise ValueError("O gabarito precisa ter uma entrada por questão.")
        available = {chr(ord("A") + offset) for offset in range(self.choices)}
        normalized = [choice.upper() if choice is not None else None for choice in self.answer_key]
        if any(choice not in available | {None} for choice in normalized):
            raise ValueError("O gabarito contém uma alternativa que não existe nesta avaliação.")
        self.answer_key = normalized
        if self.weights is None:
            self.weights = [1.0] * self.questions
        if len(self.weights) != self.questions or any(weight < 0 for weight in self.weights):
            raise ValueError("Os pesos precisam ser não negativos e ter uma entrada por questão.")
        return self


class ScanPatch(BaseModel):
    student_id: str | None = None
    answers: dict[int, str | None] | None = None
    model_confirmed: bool = False
    complete_with_ambiguous: bool = False


class PairingInput(BaseModel):
    exam_id: str
    class_id: str
    base_url: str = Field(min_length=8, max_length=500)

    @field_validator("base_url")
    @classmethod
    def trusted_camera_url(cls, value: str) -> str:
        value = value.strip()
        parsed = urlsplit(value)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError("Use HTTPS para parear o celular; HTTP só é aceito em localhost.")
        if not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
            raise ValueError("Informe somente a origem do serviço, sem usuário, caminho ou parâmetros.")
        return value.rstrip("/")
