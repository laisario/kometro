import {
  TextField,
  MenuItem,
  Typography,
  Button,
  Alert,
  Dialog,
  DialogContent,
  DialogActions,
  Stack,
  DialogTitle,
  InputAdornment,
} from '@mui/material';
import { useForm } from 'react-hook-form';
import useDefaultAssetMutations from '../hooks/useDefaultAssetMutations';

const optionalNumber = (value) => value === '' || value == null ? null : value;

const normalizeDecimal = (value) => {
  if (value === '' || value == null) return null;
  return typeof value === 'string' ? value.trim().replace(',', '.') : value;
};

const validateOptionalDecimal = (value) => {
  const normalized = normalizeDecimal(value);
  if (normalized === null) return true;
  const decimal = String(normalized);
  // DecimalField accepts signs, leading zeros and exponents. Count digits using
  // its decimal tuple rules, without converting through a JS floating point number.
  const match = decimal.match(/^([+-]?)(?:(\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?)|(\.\d(?:_?\d)*))(?:[eE]([+-]?\d(?:_?\d)*))?$/);
  if (!match || decimal.length > 1000) return 'Informe um número decimal válido.';
  const mantissa = match[2] || match[3];
  const [whole, fraction = ''] = mantissa.split('.');
  const digits = `${whole}${fraction}`.replaceAll('_', '').replace(/^0+/, '') || '0';
  const exponent = Number((match[4] || '0').replaceAll('_', '')) - fraction.replaceAll('_', '').length;
  if (!Number.isSafeInteger(exponent)) return 'Valor fora do limite permitido.';
  const decimalPlaces = exponent < 0 ? -exponent : 0;
  const totalDigits = exponent >= 0 ? digits.length + exponent : Math.max(digits.length, -exponent);
  const wholeDigits = exponent >= 0 ? totalDigits : Math.max(digits.length + exponent, 0);
  if (totalDigits > 12) return 'Use no máximo doze dígitos no total.';
  if (decimalPlaces > 2) return 'Use no máximo duas casas decimais.';
  if (wholeDigits > 10) return 'Use no máximo dez dígitos antes da vírgula.';
  return true;
};

function FormDefaultAsset({open, onClose, setInstrumentoSelecionado, adminPreview, asset, clientId}) {
  const form = useForm({ defaultValues: {
    descricao: asset?.tipoDeInstrumento?.descricao || '',
    modelo: asset?.tipoDeInstrumento?.modelo || '',
    fabricante: asset?.tipoDeInstrumento?.fabricante || '',
    procedimentoRelacionado: asset?.procedimentoRelacionado?.codigo || '',
    tipoDeServico: asset?.tipoDeServico || '',
    minimo: asset?.minimo ?? null,
    maximo: asset?.maximo ?? null,
    unidade: asset?.unidade || '',
    resolucao: asset?.tipoDeInstrumento?.resolucao ?? null,
    tipoSinal: asset?.tipoSinal || '',
    capacidadeMedicao: asset?.capacidadeDeMedicao?.valor ?? null,
    unidadeCapacidade: asset?.capacidadeDeMedicao?.unidade || '',
    precoCalibracaoNoCliente: adminPreview ? asset?.precoCalibracaoNoCliente ?? null : null,
    precoCalibracaoNoLaboratorio: adminPreview ? asset?.precoCalibracaoNoLaboratorio ?? null : null,
  }});
  const { 
    mutateCreateDefaultAsset, 
    errorDefaultAsset, 
    submitErrorMessage,
    clearFieldError,
    mutateUpdateDefaultAsset,
  } = useDefaultAssetMutations(onClose, form, setInstrumentoSelecionado)
  const fieldError = (formName, apiName = formName) => {
    const localError = form.formState.errors?.[formName]?.message;
    const apiError = errorDefaultAsset?.[apiName];
    const message = Array.isArray(apiError) ? apiError.find((item) => typeof item === 'string') : apiError;
    return localError || (typeof message === 'string' ? message : '');
  };
  const generalError = (name) => {
    const value = errorDefaultAsset?.[name];
    if (Array.isArray(value)) return value.filter((message) => typeof message === 'string').join(' ');
    return typeof value === 'string' ? value : '';
  };
  const onSubmit = (data) => {
    const normalizedData = {
      ...data,
      descricao: data.descricao.trim(),
      minimo: normalizeDecimal(data.minimo),
      maximo: normalizeDecimal(data.maximo),
      resolucao: optionalNumber(data.resolucao),
      capacidadeMedicao: optionalNumber(data.capacidadeMedicao),
      precoCalibracaoNoCliente: normalizeDecimal(data.precoCalibracaoNoCliente),
      precoCalibracaoNoLaboratorio: normalizeDecimal(data.precoCalibracaoNoLaboratorio),
    };
    const payload = adminPreview ? { ...normalizedData, cliente: clientId } : normalizedData
    if (asset?.id) {
      mutateUpdateDefaultAsset({ id: asset?.id, data: payload })
    } else {
      mutateCreateDefaultAsset(payload)
    }
  }
  return (
    <Dialog open={open} maxWidth="md" fullWidth>
      <DialogTitle>{asset?.id ? 'Editar Instrumento' : 'Cadastrar Novo Instrumento'}</DialogTitle>
      <DialogContent>
        {submitErrorMessage && <Alert severity="error" sx={{ mt: 1 }}>{submitErrorMessage}</Alert>}
        {generalError('non_field_errors') && <Alert severity="error" sx={{ mt: 1 }}>{generalError('non_field_errors')}</Alert>}
        {generalError('detail') && <Alert severity="error" sx={{ mt: 1 }}>{generalError('detail')}</Alert>}
        {generalError('cliente') && <Alert severity="error" sx={{ mt: 1 }}>{generalError('cliente')}</Alert>}
        <TextField
          sx={{ mt: 1 }}
          label="Descrição"
          fullWidth
          required
          {...form.register("descricao", {
            validate: (value) => !!value?.trim() || 'Informe a descrição.',
            onChange: () => clearFieldError('descricao'),
          })}
          error={!!fieldError('descricao')}
          helperText={fieldError('descricao')}
        />

        <Stack direction='row' gap={2} my={2}>
          <TextField label="Modelo" fullWidth {...form.register("modelo", { onChange: () => clearFieldError('modelo') })}
            error={!!fieldError('modelo')} helperText={fieldError('modelo')} />
          <TextField label="Fabricante" fullWidth {...form.register("fabricante", { onChange: () => clearFieldError('fabricante') })}
            error={!!fieldError('fabricante')} helperText={fieldError('fabricante')} />
        </Stack>

        <Stack direction={{ xs: 'column', sm: 'row' }} gap={2} mb={2}>
          <TextField label="Procedimento Relacionado" fullWidth {...form.register("procedimentoRelacionado", { onChange: () => clearFieldError('procedimento_relacionado') })}
            error={!!fieldError('procedimentoRelacionado', 'procedimento_relacionado')}
            helperText={fieldError('procedimentoRelacionado', 'procedimento_relacionado')} />
          <TextField
            label="Tipo de Serviço"
            select
            fullWidth
            value={form.watch("tipoDeServico") || ''}
            {...form.register("tipoDeServico", {
              required: 'Selecione o tipo de serviço.',
              onChange: () => clearFieldError('tipo_de_servico'),
            })}
            error={!!fieldError('tipoDeServico', 'tipo_de_servico')}
            helperText={fieldError('tipoDeServico', 'tipo_de_servico')}
          >
            <MenuItem value="A">Acreditado</MenuItem>
            <MenuItem value="NA">Não Acreditado</MenuItem>
            <MenuItem value="I">Interna</MenuItem>
          </TextField>
        </Stack>

        <Typography variant="subtitle1" mt={3} mb={2}>Característica Metrológica</Typography>

        <Stack direction={{ xs: 'column', sm: 'row' }} gap={2} mb={2}>
          <TextField
            label="Valor Mínimo"
            type="text"
            inputProps={{ inputMode: 'decimal' }}
            fullWidth
            {...form.register("minimo", {
              validate: validateOptionalDecimal,
              onChange: () => clearFieldError('minimo'),
            })}
            error={!!fieldError('minimo')}
            helperText={fieldError('minimo')}
          />

          <TextField
            label="Valor Máximo"
            type="text"
            inputProps={{ inputMode: 'decimal' }}
            fullWidth
            {...form.register("maximo", {
              validate: validateOptionalDecimal,
              onChange: () => clearFieldError('maximo'),
            })}
            error={!!fieldError('maximo')}
            helperText={fieldError('maximo')}
          />

          <TextField
            label="Unidade"
            fullWidth
            {...form.register("unidade", {
              onChange: () => clearFieldError('unidade'),
            })}
            error={!!fieldError('unidade')}
            helperText={fieldError('unidade')}
          />
        </Stack>

        <Stack direction='row' gap={2} mb={2}>
          <TextField
            label="Resolução"
            type="number"
            inputProps={{ step: "any" }}
            fullWidth
            {...form.register("resolucao", { onChange: () => clearFieldError('resolucao') })}
            error={!!fieldError('resolucao')}
            helperText={fieldError('resolucao')}
          />
          <TextField
            label="Tipo de Sinal"
            select
            fullWidth
            value={form.watch("tipoSinal") || ''}
            {...form.register("tipoSinal", {
              required: 'Selecione o tipo de sinal.',
              onChange: () => clearFieldError('tipo_sinal'),
            })}
            error={!!fieldError('tipoSinal', 'tipo_sinal')}
            helperText={fieldError('tipoSinal', 'tipo_sinal')}
          >
            <MenuItem value="A">Analógico</MenuItem>
            <MenuItem value="D">Digital</MenuItem>
          </TextField>
        </Stack>

        <Typography variant="subtitle1" mt={3} mb={2}>Capacidade de Medição</Typography>

        <Stack direction='row' gap={2}>
          <TextField
            label="Capacidade"
            type="number"
            inputProps={{ step: "any" }}
            fullWidth
            {...form.register("capacidadeMedicao", { onChange: () => clearFieldError('capacidade_medicao') })}
            error={!!fieldError('capacidadeMedicao', 'capacidade_medicao')}
            helperText={fieldError('capacidadeMedicao', 'capacidade_medicao')}
          />
          <TextField
            label="Unidade"
            fullWidth
            {...form.register("unidadeCapacidade", { onChange: () => clearFieldError('unidade_capacidade') })}
            error={!!fieldError('unidadeCapacidade', 'unidade_capacidade')}
            helperText={fieldError('unidadeCapacidade', 'unidade_capacidade')}
          />
        </Stack>

        {adminPreview && <>
          <Typography variant="subtitle1" mt={3} mb={2}>Preços calibração</Typography>

          <Stack direction='row' gap={2}>
            <TextField
              label="No cliente"
              InputProps={{
                startAdornment: (
                    <InputAdornment position="start">R$</InputAdornment>
                ),
              }}
              fullWidth
              {...form.register("precoCalibracaoNoCliente", { validate: validateOptionalDecimal, onChange: () => clearFieldError('preco_calibracao_no_cliente') })}
              error={!!fieldError('precoCalibracaoNoCliente', 'preco_calibracao_no_cliente')}
              helperText={fieldError('precoCalibracaoNoCliente', 'preco_calibracao_no_cliente')}
            />
            <TextField
              label="No laboratório"
              InputProps={{
                startAdornment: (
                    <InputAdornment position="start">R$</InputAdornment>
                ),
              }}
              fullWidth
              {...form.register("precoCalibracaoNoLaboratorio", { validate: validateOptionalDecimal, onChange: () => clearFieldError('preco_calibracao_no_laboratorio') })}
              error={!!fieldError('precoCalibracaoNoLaboratorio', 'preco_calibracao_no_laboratorio')}
              helperText={fieldError('precoCalibracaoNoLaboratorio', 'preco_calibracao_no_laboratorio')}
            />
          </Stack>
        </>}
      </DialogContent>
    
      <DialogActions sx={{ justifyContent: 'space-between' }}>
        <Button onClick={onClose}>Cancelar</Button>
        <Button onClick={() => {form.handleSubmit(onSubmit)();}} variant="contained">{asset?.id ? 'Editar Instrumento' : 'Criar Instrumento'}</Button>
      </DialogActions>
    </Dialog>
  );
}

export default FormDefaultAsset
