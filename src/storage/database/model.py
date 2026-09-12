from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, Index, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class HealthCheck(Base):
    """系统健康检查表，禁止删除。"""

    __tablename__ = "health_check"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WrongQuestion(Base):
    """学生错题记录：学生端上传错题分析后入库，教师端按班级聚合为班级错题板。"""

    __tablename__ = "wrong_questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 班级名称（学生与教师填写相同班级即可打通，做去空格归一化匹配）
    class_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="班级名称")
    # 学生信息
    student_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="学生姓名")
    subject: Mapped[str] = mapped_column(String(32), nullable=False, server_default="数学", comment="学科")
    grade: Mapped[str] = mapped_column(String(32), nullable=False, server_default="小学", comment="年级")
    # 错题内容（从分析报告中提取，用于教师端高频错题聚合）
    question_stem: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="题干")
    knowledge_point: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="主要知识点")
    error_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="错因分析")
    suggestion: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="学习建议")
    # 完整分析报告（Markdown），供教师查看详情
    report_md: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="完整分析报告(Markdown)")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_wrong_questions_class", "class_name"),
        Index("ix_wrong_questions_class_student", "class_name", "student_name"),
        Index("ix_wrong_questions_kp", "knowledge_point"),
        Index("ix_wrong_questions_created", "created_at"),
    )
