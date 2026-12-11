"""AI 出题的请求/响应模型（题目结构、生成结果、导出试卷入参）。"""

from pydantic import BaseModel


class ChoiceOption(BaseModel):
    label: str  # A/B/C/D
    text: str


class ChoiceQuestion(BaseModel):
    number: int = 0
    question: str
    options: list[ChoiceOption]
    answer: str = ""


class TrueFalseQuestion(BaseModel):
    number: int = 0
    question: str
    answer: str = ""


class ExamGenerateResponse(BaseModel):
    choice_questions: list[ChoiceQuestion] = []
    true_false_questions: list[TrueFalseQuestion] = []


class ExamExportRequest(BaseModel):
    title: str = "培训考试试卷"
    examiner: str = ""
    exam_date: str = ""
    assessment_date: str = ""
    choice_questions: list[ChoiceQuestion] = []
    true_false_questions: list[TrueFalseQuestion] = []
    multi_choice_questions: list[ChoiceQuestion] = []
    fill_blank_questions: list[TrueFalseQuestion] = []
