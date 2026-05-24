from kycai.llm.task_router import detect_task_type


def test_detect_task_type_simple():
    assert detect_task_type("Привет, как дела?") == "simple_qa"


def test_detect_task_type_code():
    assert detect_task_type("Traceback most recent call last") == "code_analysis"


def test_detect_task_type_vision_by_text():
    assert detect_task_type("Сделай OCR из screenshot") == "multimodal_vision"


def test_detect_task_type_vision_by_file_flag():
    assert detect_task_type("какой текст тут", has_file=True) == "multimodal_vision"
