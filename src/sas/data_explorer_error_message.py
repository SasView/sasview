from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget

from sas.data_load_discovery import LoadOutcome, LoadResult


class DataExplorerErrorMessage(QMessageBox):
    base_error_message = "Errors occurred:\n"
    def __init__(self, parent: QWidget, errors: list[ValueError]):
        super().__init__(parent)
        self.setIcon(QMessageBox.Icon.Critical)
        self.setWindowTitle('Data Error')
        self.format_message(errors)

    def format_message(self, errors: list[ValueError]):
        if len(errors) == 1:
            error = errors[0]
            self.setText(str(error))
        else:
            full_error_msg = self.base_error_message
            error_msg_set = set([str(err) for err in errors])
            error_msg_str = '\n'.join(error_msg_set)
            full_error_msg += f"\n{error_msg_str}"
            self.setText(full_error_msg)


class DataExplorerRemoveMessage(DataExplorerErrorMessage):
    base_error_message = "Some data could not be removed due to the following errors:\n"
    def __init__(self, parent: QWidget, errors: list[ValueError]):
        super().__init__(parent, errors)


class DataExplorerImportReport(QMessageBox):
    MAX_LISTED = 5

    def __init__(self, parent: QWidget, result: LoadResult):
        super().__init__(parent)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        nothing_loaded = result.outcome is LoadOutcome.FAILED
        self.setIcon(QMessageBox.Icon.Critical if nothing_loaded else QMessageBox.Icon.Warning)
        self.setWindowTitle("Data Loading")
        self.setTextFormat(Qt.TextFormat.PlainText)
        lines = [str(diagnostic) for diagnostic in result.diagnostics]
        listed = lines[: self.MAX_LISTED]
        if len(lines) > len(listed):
            # Only a long list is cut short; the full list is then under "Show Details..."
            listed.append(f"… and {len(lines) - len(listed)} more (see details)")
            self.setDetailedText("\n".join(lines))
        self.setText(result.summary() + "\n\n" + "\n".join(listed))
