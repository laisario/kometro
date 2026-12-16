/* global jest, describe, it, beforeEach, afterEach, expect */
import { AxiosError } from 'axios';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { enqueueSnackbar } from 'notistack';
import { axios } from '../../src/api';
import FormDefaultAsset from '../../src/assets/components/FormDefaultAsset';
import { render, mockAsset } from '../utils/test-utils';

jest.unmock('react-hook-form');
jest.unmock('react-query');
jest.mock('notistack', () => ({ enqueueSnackbar: jest.fn() }));

const response = (config, status, data, contentType = 'application/json') => ({
  config, status, data, headers: { 'content-type': contentType }, statusText: '', request: {},
});

const fail = (status, data, contentType) => async (config) => {
  throw new AxiosError('Request failed', 'ERR_BAD_RESPONSE', config, {}, response(config, status, data, contentType));
};

const succeed = async (config) => response(config, 201, { id: 25 });

const props = (overrides = {}) => ({
  open: true,
  onClose: jest.fn(),
  setInstrumentoSelecionado: jest.fn(),
  adminPreview: false,
  asset: null,
  ...overrides,
});

async function fillRequired(user) {
  await user.type(screen.getByRole('textbox', { name: /descrição/i }), 'Termômetro');
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /tipo de serviço/i }));
  await user.click(screen.getByRole('option', { name: 'Acreditado' }));
  fireEvent.mouseDown(screen.getByRole('combobox', { name: /tipo de sinal/i }));
  await user.click(screen.getByRole('option', { name: 'Digital' }));
}

describe('instrument base form through the real HTTP client', () => {
  let originalAdapter;

  beforeEach(() => {
    originalAdapter = axios.defaults.adapter;
    jest.clearAllMocks();
  });

  afterEach(() => { axios.defaults.adapter = originalAdapter; });

  it.each([
    ['+1', '+1'],
    ['.5', '.5'],
    ['1e2', '1e2'],
    ['00000000001', '00000000001'],
    ['10,50', '10.50'],
    ['10.50', '10.50'],
  ])('accepts backend-valid decimal %s without changing its value', async (entered, sent) => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(succeed);
    render(<FormDefaultAsset {...props({ adminPreview: true, clientId: 61 })} />);
    await fillRequired(user);
    fireEvent.change(screen.getByRole('textbox', { name: /no cliente/i }), { target: { value: entered } });
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    await waitFor(() => expect(axios.defaults.adapter).toHaveBeenCalledTimes(1));
    const config = axios.defaults.adapter.mock.calls[0][0];
    expect(config.url).toBe('/instrumentos-empresa/');
    expect(JSON.parse(config.data)).toEqual(expect.objectContaining({
      cliente: 61,
      preco_calibracao_no_cliente: sent,
      tipo_de_servico: 'A',
      tipo_sinal: 'D',
    }));
  });

  it.each(['1.234', '10000000000', '1e-3', '1,2,3', 'NaN'])('rejects backend-invalid decimal %s', async (entered) => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(succeed);
    render(<FormDefaultAsset {...props({ adminPreview: true, clientId: 61 })} />);
    await fillRequired(user);
    fireEvent.change(screen.getByRole('textbox', { name: /no cliente/i }), { target: { value: entered } });
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    expect(axios.defaults.adapter).not.toHaveBeenCalled();
    expect(screen.getByRole('textbox', { name: /no cliente/i })).toHaveValue(entered);
  });

  it('sends client measurement limits through the snake_case contract without losing precision', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(succeed);
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    fireEvent.change(screen.getByRole('textbox', { name: /valor mínimo/i }), { target: { value: '.5' } });
    fireEvent.change(screen.getByRole('textbox', { name: /valor máximo/i }), { target: { value: '1e2' } });
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    await waitFor(() => expect(axios.defaults.adapter).toHaveBeenCalledTimes(1));
    const payload = JSON.parse(axios.defaults.adapter.mock.calls[0][0].data);
    expect(payload).toEqual(expect.objectContaining({ minimo: '.5', maximo: '1e2' }));
    expect(payload).not.toHaveProperty('cliente');
  });

  it('retains an existing zero measurement when editing the base', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(succeed);
    render(<FormDefaultAsset {...props({ asset: mockAsset.instrumento, adminPreview: true, clientId: 61 })} />);
    expect(screen.getByRole('textbox', { name: /valor mínimo/i })).toHaveValue('0');
    await user.click(screen.getByRole('button', { name: 'Editar Instrumento' }));

    await waitFor(() => expect(axios.defaults.adapter).toHaveBeenCalledTimes(1));
    const config = axios.defaults.adapter.mock.calls[0][0];
    expect(config.method).toBe('patch');
    expect(config.url).toBe('/instrumentos-empresa/1/');
    expect(JSON.parse(config.data)).toEqual(expect.objectContaining({ minimo: 0, cliente: 61 }));
  });

  it('keeps unrelated field errors and entered data while correcting one field', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(fail(400, {
      descricao: ['Descrição rejeitada.'],
      modelo: ['Modelo rejeitado.'],
    }));
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    await user.type(screen.getByRole('textbox', { name: /modelo/i }), 'M1');
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await screen.findByText('Descrição rejeitada.');
    expect(screen.getByText('Modelo rejeitado.')).toBeInTheDocument();

    await user.type(screen.getByRole('textbox', { name: /descrição/i }), ' corrigida');
    await waitFor(() => expect(screen.queryByText('Descrição rejeitada.')).not.toBeInTheDocument());
    expect(screen.getByText('Modelo rejeitado.')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: /modelo/i })).toHaveValue('M1');
    expect(screen.getByRole('alert')).toHaveTextContent(/não foi possível/i);
  });

  it('maps snake_case choice errors and clears only the corrected choice', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(fail(400, {
      tipo_de_servico: ['Serviço rejeitado.'],
      tipo_sinal: ['Sinal rejeitado.'],
    }));
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await screen.findByText('Serviço rejeitado.');
    expect(screen.getByText('Sinal rejeitado.')).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: /tipo de serviço/i }));
    await user.click(screen.getByRole('option', { name: 'Não Acreditado' }));
    await waitFor(() => expect(screen.queryByText('Serviço rejeitado.')).not.toBeInTheDocument());
    expect(screen.getByText('Sinal rejeitado.')).toBeInTheDocument();
  });

  it('clears a non-field validation error when related form data changes', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(fail(400, { non_field_errors: ['Combinação inválida.'] }));
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await screen.findByText('Combinação inválida.');
    await user.type(screen.getByRole('textbox', { name: /modelo/i }), 'novo');
    await waitFor(() => expect(screen.queryByText('Combinação inválida.')).not.toBeInTheDocument());
    expect(screen.queryByText(/não foi possível criar/i)).not.toBeInTheDocument();
  });

  it.each([
    [400, { non_field_errors: ['Combinação inválida.'] }, 'application/json', 'Combinação inválida.'],
    [400, { detail: 'Dados inválidos.' }, 'application/json', 'Dados inválidos.'],
    [400, { inesperado: { codigo: 'x' } }, 'application/json', 'Confira os dados'],
    [400, '', 'application/json', 'Confira os dados'],
    [400, '<html>erro</html>', 'text/html', 'Confira os dados'],
    [500, '', 'text/html', 'Erro interno do servidor'],
  ])('shows a useful error for HTTP %s with response %j', async (status, data, contentType, expected) => {
    const user = userEvent.setup();
    const onClose = jest.fn();
    axios.defaults.adapter = jest.fn(fail(status, data, contentType));
    render(<FormDefaultAsset {...props({ onClose })} />);
    await fillRequired(user);
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));

    await waitFor(() => expect(screen.getAllByRole('alert').some((alert) => alert.textContent.includes(expected))).toBe(true));
    expect(screen.getByRole('textbox', { name: /descrição/i })).toHaveValue('Termômetro');
    expect(onClose).not.toHaveBeenCalled();
    expect(enqueueSnackbar).not.toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ variant: 'success' }));
  });

  it('does not expose backend details from an unexpected server failure', async () => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(fail(500, { detail: 'internal diagnostic details' }));
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await screen.findByText(/Erro interno do servidor/);
    expect(screen.queryByText('internal diagnostic details')).not.toBeInTheDocument();
  });

  it.each([
    ['ERR_NETWORK', 'Não foi possível conectar'],
    ['ECONNABORTED', 'Tempo de resposta'],
  ])('shows a useful message for %s without an HTTP response', async (code, expected) => {
    const user = userEvent.setup();
    axios.defaults.adapter = jest.fn(async (config) => { throw new AxiosError('Network failure', code, config); });
    render(<FormDefaultAsset {...props()} />);
    await fillRequired(user);
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await waitFor(() => expect(screen.getAllByRole('alert').some((alert) => alert.textContent.includes(expected))).toBe(true));
    expect(enqueueSnackbar).not.toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ variant: 'success' }));
  });

  it('clears old errors on retry and sends an edit to the existing base', async () => {
    const user = userEvent.setup();
    const onClose = jest.fn();
    axios.defaults.adapter = jest.fn().mockImplementationOnce(fail(400, { modelo: ['Modelo rejeitado.'] })).mockImplementation(succeed);
    render(<FormDefaultAsset {...props({ onClose, asset: mockAsset.instrumento })} />);
    await user.click(screen.getByRole('button', { name: 'Editar Instrumento' }));
    await screen.findByText('Modelo rejeitado.');
    expect(onClose).not.toHaveBeenCalled();
    await user.type(screen.getByRole('textbox', { name: /modelo/i }), ' novo');
    await user.click(screen.getByRole('button', { name: 'Editar Instrumento' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(axios.defaults.adapter).toHaveBeenCalledTimes(2);
    expect(axios.defaults.adapter.mock.calls[1][0].url).toBe('/instrumentos-empresa/1/');
    expect(axios.defaults.adapter.mock.calls[1][0].method).toBe('patch');
  });

  it('preserves client values after a failed create and clears errors on retry', async () => {
    const user = userEvent.setup();
    const onClose = jest.fn();
    axios.defaults.adapter = jest.fn().mockImplementationOnce(fail(400, { modelo: ['Modelo inválido.'] })).mockImplementation(succeed);
    render(<FormDefaultAsset {...props({ onClose })} />);
    await fillRequired(user);
    await user.type(screen.getByRole('textbox', { name: /modelo/i }), 'M1');
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await screen.findByText('Modelo inválido.');
    expect(screen.getByRole('textbox', { name: /modelo/i })).toHaveValue('M1');
    expect(onClose).not.toHaveBeenCalled();
    await user.type(screen.getByRole('textbox', { name: /modelo/i }), ' corrigido');
    await user.click(screen.getByRole('button', { name: 'Criar Instrumento' }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(axios.defaults.adapter).toHaveBeenCalledTimes(2);
    expect(JSON.parse(axios.defaults.adapter.mock.calls[1][0].data).modelo).toBe('M1 corrigido');
  });
});
