// CI pipeline: unit tests, then the closed-loop validation suite. Both publish JUnit
// results so Jenkins shows each test case; reports and CAN logs are archived.
pipeline {
    agent any
    options { timestamps() }
    parameters {
        string(name: 'ECU_CONFIG', defaultValue: 'configs/ecu_v3.yaml', description: 'ECU calibration under test')
        booleanParam(name: 'RUN_SWEEP', defaultValue: false, description: 'Also run the fast-charge envelope sweep')
    }
    stages {
        stage('Setup') {
            steps {
                sh 'python3 -m venv .venv && . .venv/bin/activate && pip install -q -r requirements.txt'
            }
        }
        stage('Unit and integration tests') {
            steps {
                sh '. .venv/bin/activate && mkdir -p reports && python -m pytest -q --junitxml=reports/pytest.xml'
            }
        }
        stage('Validation suite') {
            steps {
                sh '. .venv/bin/activate && python -m coolbench run --ecu-config "$ECU_CONFIG" --out reports/ci --log-asc --csv'
            }
        }
        stage('Envelope sweep') {
            when { expression { params.RUN_SWEEP } }
            steps {
                sh '. .venv/bin/activate && python -m coolbench sweep --ecu-config "$ECU_CONFIG" --out reports/ci/sweep'
            }
        }
    }
    post {
        always {
            junit allowEmptyResults: true, testResults: 'reports/pytest.xml, reports/ci/junit.xml'
            archiveArtifacts allowEmptyArchive: true, artifacts: 'reports/ci/**'
        }
    }
}
