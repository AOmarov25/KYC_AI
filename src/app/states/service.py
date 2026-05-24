from aiogram.fsm.state import State, StatesGroup


class ServiceStates(StatesGroup):
    waiting_input = State()
