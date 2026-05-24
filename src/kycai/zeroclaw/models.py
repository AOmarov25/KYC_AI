from pydantic import BaseModel


class AgentCreate(BaseModel):
    user_id: str
    model: str


class AgentResponse(BaseModel):
    agent_id: str
    status: str


class MessageRequest(BaseModel):
    message: str


class MessageResponse(BaseModel):
    reply: str
