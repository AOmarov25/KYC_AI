from aiogram.fsm.state import State, StatesGroup


class Onboarding(StatesGroup):
    choosing_language = State()
    choosing_timezone = State()
    waiting_access_code = State()
