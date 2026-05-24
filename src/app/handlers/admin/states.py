from aiogram.fsm.state import StatesGroup, State


class AdminStates(StatesGroup):
    search = State()
    broadcast = State()
    add_balance = State()
    reply_to_user = State()
    add_template_name = State()
    add_template_body = State()
    admin_password = State()
    admin_2fa = State()
    edit_template_id = State()
    edit_template_name = State()
    edit_template_body = State()
    broadcast_schedule_enter_time = State()
