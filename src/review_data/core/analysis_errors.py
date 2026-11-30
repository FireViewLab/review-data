"""분석 요청 실패. kind는 운영 화면과 재시도 판단에 쓰는 원인 구분이고, 메시지는 저장하지 않는다."""


class AnalysisError(Exception):
    def __init__(self, message: str, retryable: bool = False, kind: str = "validation"):
        super().__init__(message)
        self.retryable = retryable
        self.kind = kind
