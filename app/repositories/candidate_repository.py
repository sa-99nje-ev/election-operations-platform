from sqlalchemy.ext.asyncio import AsyncSession
"""
Candidate repository for database operations on Candidate entities.

This module implements the CandidateRepository class that provides specialized
database operations for Candidate entities.
"""

from typing import Optional, List
from sqlalchemy import or_, and_
import uuid

from app.models.candidate import Candidate
from .base import BaseRepository


class CandidateRepository(BaseRepository[Candidate]):
    """
    Repository for Candidate entity operations.

    Provides specialized queries and operations for Candidate entities beyond
    the generic CRUD operations from BaseRepository.
    """

    def __init__(self, session: AsyncSession):
        """
        Initialize CandidateRepository with Candidate model class.

        Args:
            session: SQLAlchemy database session
        """
        super().__init__(Candidate, session)
